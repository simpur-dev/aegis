<script setup lang="ts">
import { ConfigProvider as AConfigProvider } from 'ant-design-vue'
import { computed, defineAsyncComponent, onBeforeUnmount, onMounted, provide, ref, watch } from 'vue'
import { assistantDrawerKey, useAssistantContext } from '@/components/assistant/assistantContext'
import { START_LOCATION, useRoute, useRouter } from 'vue-router'
import type { ThemeConfig } from 'ant-design-vue/es/config-provider/context'
import zhCN from 'ant-design-vue/es/locale/zh_CN'
import { RightOutlined, WarningFilled } from '@ant-design/icons-vue'

import api from '@/api/client'
import { authRejected, serviceToken } from '@/api/serviceToken'
import ServiceTokenBar from '@/components/ServiceTokenBar.vue'
import AssistantDock from '@/components/assistant/AssistantDock.vue'
import { useAlerts } from '@/composables/useAlerts'
import { useEventStream } from '@/composables/useEventStream'
import { clearHandlingSpace, useHandlingSpace } from '@/composables/useHandlingSpace'
import AccessScope from '@/components/AccessScope.vue'
import { accessRevision, account, canChat, checkingAccess, enforced, isDuty, project } from '@/api/access'
import { researchEntryFrom } from '@/components/research/researchEntry'
import { antdTheme } from '@/theme/antd'
import { WORKSPACES, workspaceFor } from '@/router'
import { useTheme } from '@/theme/useTheme'
import { navigateWithGlide, vGlide } from '@/utils/tabGlide'
import { installSelectA11y } from '@/utils/selectA11y'
import type AssistantView from '@/views/AssistantView.vue'

const route = useRoute()
const router = useRouter()
const HazardResearch = defineAsyncComponent(() => import('@/components/research/HazardResearch.vue'))
const projectResearch = computed(() => route.name === 'workflow' && !!project.value)
const projectEntry = computed(() => researchEntryFrom(route.query))
const clearingLinks = ref(false)
const allowed = computed(() => {
  if (!enforced.value) return true
  if (route.name === 'assistant') return canChat.value
  // This view loads only the project's frozen /hazards/runs/.../evidence.
  // The general data workbench and job endpoints remain duty-only.
  if (route.name === 'data-processing' && route.query.research_run !== undefined) return !!project.value
  if (route.name === 'reviews' || (route.name === 'workflow' && route.query.mode === 'research')) return !!project.value
  return projectResearch.value || isDuty.value
})
watch(accessRevision, () => clearHandlingSpace(), { flush: 'sync' })
// 初次登录保留业务深链，由新身份在服务端核验；切换项目或退出时清除上一身份的对象引用。
watch([project, account], async ([next, user], [previous, before]) => {
  if (!enforced.value) return
  if ((previous && previous.project_id !== next?.project_id) || (before && user !== before)) {
    if (!Object.keys(route.query).length) return
    clearingLinks.value = true
    try { await router.replace({ query: {}, hash: route.hash }) }
    finally { clearingLinks.value = false }
  }
})
// 首次直达子页时，懒加载期间的 START_LOCATION 还没有工作区。只预览导航，不提前启动业务请求。
const opening = computed(() => router.currentRoute.value === START_LOCATION)
const navRoute = computed(() => opening.value ? router.resolve(router.options.history.location) : route)
const openingFailed = ref(false)
void router.isReady().catch(() => { openingFailed.value = true })
const contentRegion = ref<HTMLElement | null>(null)
const assistantDock = ref<InstanceType<typeof AssistantDock> | null>(null)
const assistantView = ref<InstanceType<typeof AssistantView> | null>(null)
const assistantOpen = ref(false)
provide(assistantDrawerKey, {
  open: assistantOpen,
  toggle: trigger => assistantDock.value?.toggle(trigger),
})
watch(assistantDock, (dock) => { if (!dock) assistantOpen.value = false })
const immersive = computed(() => route.meta?.immersive === true)
const workspace = computed(() => workspaceFor(navRoute.value))
const dataWorkspace = computed(() => workspace.value.key === 'data')
const mobileItems = WORKSPACES.filter((item) => item.key !== 'assistant')
const { assistantTarget } = useAssistantContext()

// 页头告警打开的抽屉在手机上覆盖整个工作区，点底栏时一并收起。
function closeMobileDrawer(event: MouseEvent) {
  if (!assistantOpen.value || event.button !== 0 || event.ctrlKey || event.metaKey || event.shiftKey || event.altKey) return
  if (event.target instanceof Element && event.target.closest('a')) assistantDock.value?.close()
}

function workspaceCurrent(key: string, path: string): 'page' | 'location' | undefined {
  if (workspace.value.key !== key) return undefined
  return navRoute.value.path === path ? 'page' : 'location'
}

watch([() => route.path, () => route.hash], () => {
  if (contentRegion.value) contentRegion.value.scrollTop = 0
}, { flush: 'post' })

const health = ref<{ status: string; version: string } | null>()
const probing = computed(() => health.value === undefined)
const { events, connected, stalled } = useEventStream()
const summaryOnly = computed(() => route.name === 'dashboard' || route.name === 'atami-case')
const alertDetailsActive = computed(() => isDuty.value && (assistantOpen.value || !!route.name && !summaryOnly.value))
const handlingActive = computed(() => isDuty.value && (assistantOpen.value || route.name === 'assistant'))
// 顶栏和助手共用处置状态。总览由自己的摘要接口供数。
const { attachStream, urgentCount, urgentDrillCount, refresh } = useAlerts()
attachStream({ events, connected, active: alertDetailsActive })
watch(alertDetailsActive, (active) => { if (active) refresh() }, { immediate: true })
const showPendingAlertEntry = computed(() => isDuty.value && !summaryOnly.value && urgentCount.value > 0)
const drillsOnly = computed(() => urgentDrillCount.value > 0 && urgentDrillCount.value === urgentCount.value)
const urgentAlertSummary = computed(() =>
  `${urgentCount.value} 条红色或橙色告警待确认${urgentDrillCount.value ? `，其中演练 ${urgentDrillCount.value} 条` : ''}`,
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
  if (probing.value) return '事件流连接中'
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
    probing.value ? '正在检查后端连接' : health.value ? `后端在线 v${health.value.version}` : '后端不可达：取数与操作都会失败',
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
    <div class="app-shell" :class="{ 'is-immersive': immersive, 'has-map': route.name === 'map', 'is-processing': route.name === 'data-processing', 'is-command': route.name === 'dashboard' || route.name === 'warnings', 'is-dashboard': route.name === 'dashboard', 'is-warnings': route.name === 'warnings', 'is-reviews': route.name === 'reviews', 'is-data-workspace': dataWorkspace, 'is-assistant': route.name === 'assistant', 'is-drill': route.name === 'monitor' && route.hash === '#drill' }">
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
                <img src="/aegis-wordmark-1x.png"
                  srcset="/aegis-wordmark-1x.png 1x, /aegis-wordmark-2x.png 2x, /aegis-wordmark-3x.png 3x"
                  alt="AEGIS" width="144" height="48" decoding="async" />
              </span>
              <span class="topbrand__name">山地灾害协同调控平台</span>
              <span class="topbrand__short" aria-hidden="true">山地灾害调控</span>
            </div>
            <nav v-glide:pill class="topnav" aria-label="主导航">
              <span class="topnav__highlight tab-glider" aria-hidden="true">
                <span class="topnav__lens"><span class="topnav__shine" /></span>
              </span>
              <RouterLink v-for="(item, index) in WORKSPACES" :key="item.key" :to="item.key === 'assistant' ? assistantTarget : item.to" custom v-slot="{ href, navigate }">
                <a
                  :href="href"
                  class="topnav__item"
                  :aria-current="workspaceCurrent(item.key, item.to)"
                  :data-testid="item.key === 'assistant' ? 'assistant-entry' : `nav-${item.key}`"
                  @click="navigateWithGlide($event, navigate)"
                >
                  <span class="topnav__number" aria-hidden="true">0{{ index + 1 }}</span>
                  <span>{{ item.label }}</span>
                </a>
              </RouterLink>
            </nav>

            <div class="topbar-right">
              <div class="nav-status" :title="statusTitle" data-testid="nav-status">
                <span class="status-fact">
                  <span class="status-dot" :class="probing ? '' : health ? 'ok' : 'bad'" aria-hidden="true"></span>
                  <span class="status-pill__text status-pill__text--full">{{ probing ? '后端连接中' : health ? '后端在线' : '后端不可达' }}</span>
                  <span class="status-pill__text status-pill__text--short" aria-hidden="true">{{ probing ? '连接中' : health ? '在线' : '离线' }}</span>
                </span>
                <span v-if="isDuty" class="status-fact" data-testid="stream-badge">
                  <span class="status-dot" :class="probing ? '' : connected && health ? 'live' : 'bad'" aria-hidden="true"></span>
                  <span class="status-pill__text status-pill__text--full">{{ streamLabel }}</span>
                  <span class="status-pill__text status-pill__text--short" aria-hidden="true">{{ probing ? '流连接中' : !health ? '流中断' : connected ? '流已连接' : '流重连' }}</span>
                </span>
                <span v-if="isDuty" class="status-fact status-fact--events" data-testid="events-badge" title="最近事件条数">
                  <span class="events-count">{{ events.length }}</span>
                  <span class="status-pill__text">事件</span>
                </span>
              </div>
              <button
                v-if="showPendingAlertEntry"
                class="nav-alert"
                :class="{ 'nav-alert--drill': drillsOnly }"
                type="button"
                :aria-label="`打开待确认告警，${urgentAlertSummary}`"
                :title="urgentAlertSummary"
                data-testid="pending-alert-entry"
                @click="showPendingAlerts"
              >
                <WarningFilled class="nav-alert__icon" aria-hidden="true" />
                <span class="nav-alert__label" aria-hidden="true">{{ drillsOnly ? '演练' : '待确认' }}</span>
                <strong class="nav-alert__count" aria-hidden="true">{{ urgentCount }}</strong>
                <RightOutlined class="nav-alert__chevron" aria-hidden="true" />
              </button>
              <div v-glide:pill class="theme-switch" role="group" aria-label="主题">
                <span class="tab-glider" aria-hidden="true" />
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
            </div>
          </div>
          <nav v-if="workspace.pages && navRoute.name !== 'map'" :key="workspace.key" v-glide:pill class="workspace-nav" :aria-label="workspace.label">
            <span class="tab-glider" aria-hidden="true" />
            <RouterLink v-for="page in workspace.pages" :key="page.to" :to="page.to" custom v-slot="{ href, navigate, isExactActive }">
              <a
                :href="href"
                class="workspace-nav__item"
                :aria-current="(opening ? navRoute.path === router.resolve(page.to).path : isExactActive)
                  && (page.matchesQuery?.(navRoute.query) ?? true) ? 'page' : undefined"
                @click="navigateWithGlide($event, navigate)"
              >
                {{ page.label }}
              </a>
            </RouterLink>
          </nav>
          <div v-else-if="navRoute.name !== 'map'" class="workspace-nav workspace-nav--spacer" aria-hidden="true"></div>
        </header>
        <AccessScope v-if="enforced" />

        <main
          id="aegis-main"
          ref="contentRegion"
          tabindex="-1"
          class="main-content"
          :class="{ 'is-immersive': immersive, 'is-map': route.name === 'map', 'is-desk': route.name === 'assistant', 'is-overview': route.name === 'dashboard' }"
        >
          <p v-if="opening" class="route-opening" role="status">
            <template v-if="openingFailed">页面加载失败，<a :href="navRoute.fullPath">重新加载</a></template>
            <template v-else>正在打开{{ navRoute.meta.title || workspace.label }}…</template>
          </p>
          <p v-else-if="clearingLinks" class="route-opening" role="status">正在切换身份…</p>
          <section v-else-if="!allowed" class="scope-note" role="status">
            <template v-if="!checkingAccess">
              <h2>{{ !account ? '请先登录' : !canChat ? '请选择研究项目' : isDuty ? '需要科研身份' : '需要值班身份' }}</h2>
              <p v-if="!account">在上方填写个人编号与令牌，验证后显示可用的身份和项目。</p>
              <p v-else-if="project">当前项目可使用 <RouterLink to="/workflow?mode=research">多智能体研究</RouterLink> 和 <RouterLink to="/assistant">智能助手</RouterLink>。</p>
              <p v-else>在上方选择已获授权的研究项目。没有可选项目时，请联系项目管理员。</p>
              <ServiceTokenBar v-if="immersive" />
            </template>
          </section>
          <div v-else-if="projectResearch" :key="accessRevision" class="project-research">
            <HazardResearch :entry="projectEntry" @entry-consumed="router.replace({ query: {mode: 'research'} })" />
          </div>
          <RouterView v-else :key="accessRevision" v-slot="{ Component }">
            <component :is="Component" v-if="route.name === 'assistant'" ref="assistantView" />
            <component :is="Component" v-else />
          </RouterView>
          <!-- 服务令牌条常驻页脚：一台机器填一次，但"这台开了鉴权"必须每页都说得出口（§4.8.1） -->
          <details v-if="route.name === 'dashboard' || route.name === 'warnings'" class="overview-settings" :open="authRejected">
            <summary>服务令牌设置 · {{ authRejected ? '验证失败' : serviceToken ? '已设置' : '未设置' }}</summary>
            <ServiceTokenBar />
          </details>
          <ServiceTokenBar v-else-if="!opening && !immersive && (authRejected || (route.name !== 'metrics' && route.name !== 'monitor'))" />
          <!-- 页脚跟着内容走，不钉在视口底：钉着的话每一页都永久吃掉一条，
               而编排页那种"占满一屏"的布局还要去猜它的高度 -->
          <footer v-if="!opening && !immersive" class="footer">
            AEGIS · 山地灾害协同调控平台 ｜ 值班 · 监测 · 处置 · 复盘
          </footer>
        </main>

        <nav class="mobile-nav" aria-label="主导航" data-testid="mobile-nav" @click.capture="closeMobileDrawer">
          <div v-glide:glass class="mobile-nav__group mobile-glass">
            <span aria-hidden="true" class="tab-glider mobile-nav__lens">
              <span class="mobile-nav__shine" />
            </span>
            <RouterLink v-for="item in mobileItems" :key="item.key" :to="item.to" custom v-slot="{ href, navigate }">
              <a
                :href="href"
                class="mobile-nav__item"
                draggable="false"
                :aria-current="workspaceCurrent(item.key, item.to)"
                :aria-label="item.label"
                :data-testid="`mobile-nav-${item.key}`"
                @click="navigateWithGlide($event, navigate)"
              >
                <svg class="mobile-nav__icon" viewBox="0 0 24 24" fill="none" stroke="currentColor"
                  stroke-width="1.85" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true">
                  <g v-if="item.key === 'duty'">
                    <path d="M4.3 19A9.65 9.65 0 1 1 19.7 19c-.6.65-1.24.9-2.06.9H6.36c-.82 0-1.46-.25-2.06-.9Z" />
                    <path d="M5.8 13.3H7m.7-4.6.85.85M12 6.9v1.15m6.2 5.25H17M12 14.3l4.7-5.9" />
                    <circle cx="12" cy="14.3" r="1.22" fill="currentColor" />
                  </g>
                  <g v-else-if="item.key === 'research'">
                    <path d="M10.6 7.6 6.8 15M13.4 7.6l3.8 7.4M8.6 17.8h6.8" />
                    <circle cx="12" cy="5.2" r="2.9" />
                    <circle cx="5.5" cy="17.8" r="3" />
                    <circle cx="18.5" cy="17.8" r="3" />
                  </g>
                  <g v-else>
                    <ellipse cx="12" cy="6" rx="8.25" ry="3.5" />
                    <path d="M3.75 6v12c0 1.93 3.7 3.5 8.25 3.5s8.25-1.57 8.25-3.5V6M3.75 12c0 1.93 3.7 3.5 8.25 3.5s8.25-1.57 8.25-3.5" />
                  </g>
                </svg>
                <span>{{ item.short }}</span>
              </a>
            </RouterLink>
          </div>
          <RouterLink
            :to="assistantTarget"
            class="mobile-assistant mobile-glass"
            :aria-label="!showPendingAlertEntry && urgentCount ? `智能助手，${urgentAlertSummary}` : '智能助手'"
            data-testid="mobile-assistant"
          >
            <svg class="mobile-nav__icon" viewBox="0 0 26 26" fill="currentColor" aria-hidden="true">
              <path d="M10.5 5.2c.22-.92 1.52-.92 1.74 0 1.37 5.64 2.75 7.02 8.4 8.39.91.23.91 1.52 0 1.75-5.65 1.37-7.03 2.75-8.4 8.39-.22.92-1.52.92-1.74 0-1.37-5.64-2.75-7.02-8.39-8.39-.92-.23-.92-1.52 0-1.75 5.64-1.37 7.02-2.75 8.39-8.39Z" />
              <path d="M20.35 1.2c.68 3.17 1.34 3.83 4.5 4.5-3.16.67-3.82 1.33-4.5 4.5-.67-3.17-1.33-3.83-4.5-4.5 3.17-.67 3.83-1.33 4.5-4.5Z" stroke="currentColor" stroke-width="1.3" stroke-linejoin="round" />
            </svg>
            <span>助手</span>
            <span v-if="!showPendingAlertEntry && urgentCount" class="mobile-assistant__dot" aria-hidden="true" />
          </RouterLink>
        </nav>
      </div>
      <!-- 全站悬浮的智能助手：所有页面都有（含沉浸式编排页），位置/开合自己持久化 -->
      <!-- 助手页本身就是全屏会话：再叠一份抽屉会出现两份共享同一会话的时间线 -->
      <AssistantDock
        v-if="canChat && route.name && route.name !== 'assistant'"
        :key="accessRevision"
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
.scope-note { margin: 6vh auto; padding: 24px; width: min(94%, 540px); }
.scope-note a { color: var(--aeg-color-brand); text-decoration: underline; }
.project-research { position: relative; height: 100%; }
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
  /* 手机用底部独立入口，告警仍可从页头展开同一抽屉。 */
  .app-shell .assistant-dock { display: none; }
}

/* 编辑面板已有同一抽屉的入口，不让浮球压在表单或滚动条上。 */
.app-shell:has(.ed-panel__assistant) .assistant-dock { display: none; }

.topnav {
  grid-area: nav;
  position: relative;
  isolation: isolate;
  justify-self: center;
  align-self: center;
  display: grid;
  /* 标签按内容取宽，余量均分。长短名称的编号和两侧留白保持等距。 */
  grid-template-columns: repeat(4, minmax(0, auto));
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
  .topnav, .mobile-glass {
    -webkit-backdrop-filter: var(--nav-filter, blur(12px));
    backdrop-filter: var(--nav-filter, blur(12px));
  }
  .mobile-glass { --nav-surface: var(--nav-fill); }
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
  background: linear-gradient(109deg, transparent 15%, color-mix(in srgb, var(--workspace-sky) 48%, transparent) 46%,
    var(--aeg-color-glass-border) 53%, transparent 81%);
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
.topnav__item[data-glide-active] {
  color: var(--aeg-color-text);
}
.topnav__item:not([data-glide-active]):hover {
  background: var(--aeg-color-brand-soft);
  transform: translateY(-1px);
}
.topnav__item:active,
.topnav__item:not([data-glide-active]):hover:active {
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
  transition: background-color var(--aeg-motion-base) ease, color var(--aeg-motion-fast) ease,
    border-color var(--aeg-motion-base) ease, box-shadow var(--aeg-motion-slow) ease;
}
.topnav__item[data-glide-active] .topnav__number {
  border-color: var(--aeg-color-glass-border);
  background: linear-gradient(140deg, var(--workspace-sky), var(--aeg-color-brand-hover));
  color: var(--aeg-color-command-deep);
  box-shadow: 0 0 15px var(--aeg-color-command-glow), inset 0 1px var(--aeg-color-glass-border);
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
  .topnav__item:not([data-glide-active]):hover,
  .topnav__item:not([data-glide-active]):hover:active {
    transform: none;
  }
}
@media (forced-colors: active) {
  .topnav__item[aria-current],
  .workspace-nav__item[aria-current],
  .mobile-nav__item[aria-current],
  .mobile-assistant[aria-current],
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
}
/* 沿用原稿取景，透明字标在两种主题中使用同一组分辨率。 */
.topbrand__mark img {
  position: absolute;
  top: 50%;
  left: 50%;
  width: 131%;
  height: auto;
  display: block;
  transform: translate(-50%, -50%);
  filter: brightness(0);
}
html[data-theme='dark'] .topbrand__mark img {
  filter: brightness(.94);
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
.workspace-nav__item[data-glide-active] {
  color: var(--aeg-color-text);
}
.workspace-nav > .tab-glider,
.theme-switch > .tab-glider {
  border: 1px solid var(--nav-selected-edge);
  border-radius: var(--aeg-radius-pill);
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
.nav-alert--drill {
  background: var(--aeg-color-brand-soft);
  color: var(--aeg-color-overview-accent);
  border-color: var(--aeg-color-brand-line);
}
.nav-alert--drill .nav-alert__count { color: inherit; }
html[data-theme='dark'] .nav-alert:not(.nav-alert--drill) {
  border-color: color-mix(in srgb, var(--aeg-color-status-danger) 72%, var(--aeg-tag-red-line));
  background: radial-gradient(ellipse at 55% 0, color-mix(in srgb, var(--aeg-color-status-danger) 22%, transparent), transparent 76%), var(--aeg-tag-red-bg);
  box-shadow: inset 0 1px 4px color-mix(in srgb, var(--aeg-color-status-danger) 25%, transparent);
}
.nav-alert--drill:is(:hover, :focus-visible) { border-color: currentColor; outline-color: currentColor; }
.nav-alert:not(.nav-alert--drill):hover {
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
  color: var(--aeg-color-text);
}

.main-content {
  flex: 1;
  min-height: 0;
  overflow-y: auto;
  padding: var(--aeg-space-s5) var(--aeg-space-s6);
  transition: margin-right var(--aeg-motion-base) ease;
}
.route-opening {
  margin-block: var(--aeg-space-s5);
  color: var(--aeg-color-text-secondary);
  text-align: center;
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

.mobile-nav {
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
  .nav-alert:not(.nav-alert--drill) .nav-alert__label, .nav-alert__chevron, .nav-alert--drill .nav-alert__icon { display: none; }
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
  .app-shell {
    --nav-size: clamp(58px, 16.4vw, 66px);
    --nav-gap: 8px;
    --nav-safe: max(10px, env(safe-area-inset-bottom, 0px));
    --aeg-bottom-nav-height: calc(var(--nav-size) + var(--nav-gap) + var(--nav-safe));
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
  /* 底栏本身透明，滚动页从玻璃下方经过。画布、对话输入区与抽屉单独预留高度。 */
  .main-content:not(.is-immersive, .is-map, .is-desk) {
    margin-block-end: calc(-1 * var(--aeg-bottom-nav-height));
    padding-block-end: var(--aeg-bottom-nav-height);
    scroll-padding-block-end: var(--aeg-bottom-nav-height);
  }
  .mobile-nav {
    --nav-base: var(--aeg-color-overview-panel);
    --nav-ink: color-mix(in srgb, var(--aeg-color-text) 76%, var(--aeg-color-text-muted));
    --nav-accent: color-mix(in srgb, var(--workspace-sky) 38%, white);
    --nav-filter: blur(19px) saturate(165%);
    --nav-fill: color-mix(in srgb, var(--nav-base) 67%, transparent);
    --nav-edge: color-mix(in srgb, var(--aeg-color-command-line) 38%, transparent);
    --nav-rim: color-mix(in srgb, white 76%, transparent);
    --nav-shadow: color-mix(in srgb, var(--aeg-color-space-globe) 40%, transparent);
    --nav-tint: color-mix(in srgb, var(--workspace-sky) 24%, transparent);
    --nav-iris: color-mix(in srgb, var(--aeg-color-editor-accent-violet) 32%, transparent);
    position: relative;
    z-index: 2;
    display: grid;
    grid-template-columns: minmax(0, 1fr) var(--nav-size);
    gap: clamp(10px, 3vw, 16px);
    flex: 0 0 var(--aeg-bottom-nav-height);
    box-sizing: border-box;
    width: min(100%, 500px);
    align-self: center;
    padding: var(--nav-gap) clamp(12px, 4vw, 22px) var(--nav-safe);
    pointer-events: none;
    user-select: none;
    -webkit-user-select: none;
  }
  .mobile-nav::before {
    content: '';
    position: absolute;
    z-index: -1;
    inset: -12px calc(50% - 50vw) 0;
    background: linear-gradient(transparent, color-mix(in srgb, var(--aeg-color-command-deep) 52%, transparent) 43%,
      var(--aeg-color-command-deep) 97%);
    pointer-events: none;
  }
  html[data-theme='light'] .mobile-nav {
    --nav-accent: var(--aeg-color-brand-active);
    --nav-base: var(--aeg-color-card);
    --nav-fill: color-mix(in srgb, var(--nav-base) 78%, transparent);
    --nav-rim: white;
    --nav-shadow: color-mix(in srgb, var(--aeg-color-chart-hero-from) 18%, transparent);
    --nav-tint: color-mix(in srgb, var(--aeg-color-chart-bar-p50-from) 17%, transparent);
    --nav-iris: color-mix(in srgb, var(--aeg-color-editor-accent-violet) 13%, transparent);
  }
  .mobile-glass {
    position: relative;
    isolation: isolate;
    height: var(--nav-size);
    box-sizing: border-box;
    border-radius: var(--aeg-radius-pill);
    pointer-events: auto;
    -webkit-tap-highlight-color: transparent;
    background:
      radial-gradient(ellipse 75% 36% at 22% 0%, color-mix(in srgb, white 13%, transparent), transparent),
      linear-gradient(160deg, color-mix(in srgb, white 8%, transparent), transparent 50%),
      var(--nav-surface, var(--nav-base));
    box-shadow:
      0 8px 20px var(--nav-shadow), 0 2px 5px var(--nav-shadow),
      inset 0 0 0 1px var(--nav-edge), inset 0 1px 6px var(--aeg-color-glass-border);
  }
  /* 两段掠光只落在玻璃边沿，避免把标签也提亮。 */
  .mobile-glass::before, .mobile-nav__lens::before {
    content: '';
    position: absolute;
    inset: 0;
    padding: 1px;
    border-radius: inherit;
    background: linear-gradient(155deg, var(--nav-rim) 3%, var(--nav-edge) 35%, transparent 58%, var(--nav-rim) 100%);
    -webkit-mask: linear-gradient(white 0 0) content-box, linear-gradient(white 0 0);
    -webkit-mask-composite: xor;
    mask-composite: exclude;
    pointer-events: none;
  }
  .mobile-nav__group {
    display: grid;
    grid-template-columns: repeat(3, minmax(0, 1fr));
    padding: 5px;
    touch-action: pan-y pinch-zoom;
  }
  .mobile-nav__lens {
    overflow: hidden;
    border-radius: inherit;
    background:
      radial-gradient(ellipse 57% 23% at 49% -4%, color-mix(in srgb, var(--nav-rim) 45%, transparent), transparent),
      radial-gradient(ellipse at 48% 124%, var(--nav-tint), transparent 75%),
      linear-gradient(150deg, var(--nav-tint), var(--aeg-color-brand-soft));
    box-shadow:
      inset 0 1px 3px var(--aeg-color-glass-border), inset 0 -1px 5px var(--nav-tint),
      0 2px 9px var(--aeg-color-brand-soft), 0 0 15px var(--nav-tint);
  }
  .mobile-nav__shine {
    position: absolute;
    inset: 0 auto 0 0;
    width: 62%;
    opacity: 0;
    background: linear-gradient(115deg, transparent, var(--nav-tint) 37%, var(--nav-rim) 51%, transparent 77%);
  }
  .mobile-nav__item, .mobile-assistant {
    display: flex;
    flex-direction: column;
    align-items: center;
    justify-content: center;
    gap: 3px;
    min-width: 0;
    border-radius: inherit;
    font-size: clamp(11px, 3.05vw, 12px);
    font-weight: 600;
    line-height: 1.15;
    white-space: nowrap;
    text-decoration: none;
    -webkit-tap-highlight-color: transparent;
    -webkit-touch-callout: none;
    -webkit-user-drag: none;
  }
  .mobile-nav__item { color: var(--nav-ink); border-radius: var(--aeg-radius-pill); }
  .mobile-nav__icon {
    width: 24px;
    height: 24px;
    flex: none;
    pointer-events: none;
  }
  .mobile-nav__item[data-glide-active] { color: var(--nav-accent); }
  .mobile-nav__item[data-glide-active] .mobile-nav__icon {
    filter: drop-shadow(0 1px 5px var(--nav-tint));
  }
  .mobile-assistant {
    border-radius: 50%;
    color: var(--aeg-color-text);
    touch-action: manipulation;
    box-shadow: 0 6px 18px var(--nav-shadow), 0 0 14px var(--nav-tint),
      inset 0 1px 5px var(--aeg-color-glass-border), inset 0 0 0 1px var(--nav-edge);
  }
  .mobile-assistant::after {
    content: '';
    position: absolute;
    inset: 0;
    z-index: -1;
    border-radius: inherit;
    background:
      radial-gradient(ellipse at 14% 18%, var(--nav-tint) 8%, transparent 62%),
      radial-gradient(ellipse at 93% 82%, var(--nav-iris) 6%, transparent 70%);
  }
  .mobile-assistant .mobile-nav__icon {
    width: 24px;
    height: 24px;
    color: var(--nav-accent);
    filter: drop-shadow(0 1px 5px var(--nav-tint));
  }
  .mobile-assistant[aria-current] {
    color: var(--nav-accent);
    box-shadow: 0 4px 14px var(--nav-shadow), 0 0 15px var(--aeg-color-command-glow),
      inset 0 0 0 1.5px var(--workspace-sky), inset 0 0 16px var(--nav-tint);
  }
  .mobile-assistant[aria-current]::after {
    inset: 5px;
    background: linear-gradient(145deg, var(--nav-tint), var(--nav-iris));
  }
  .mobile-assistant__dot {
    position: absolute;
    top: 4px;
    right: 4px;
    width: 10px;
    height: 10px;
    border: 2px solid var(--nav-base);
    border-radius: 50%;
    background: var(--aeg-color-status-danger);
  }
  .mobile-nav a:focus-visible {
    outline: 2px solid var(--nav-accent);
    outline-offset: -3px;
  }
  @media (prefers-reduced-motion: no-preference) {
    .mobile-nav__icon, .mobile-assistant {
      transition: transform var(--aeg-motion-slow) cubic-bezier(.2,.83,.32,1.36),
        color var(--aeg-motion-base) ease, box-shadow var(--aeg-motion-slow) ease;
    }
    .mobile-nav__item:active .mobile-nav__icon, .mobile-assistant:active { transform: scale(.9); }
    .mobile-nav__group[data-scrubbing] .mobile-nav__lens {
      background-color: var(--nav-tint);
      box-shadow: inset 0 1px 4px var(--nav-rim), 0 4px 18px var(--nav-shadow);
      scale: 1 1.08;
    }
    .mobile-assistant[aria-current] .mobile-nav__icon { transform: scale(1.1) rotate(8deg); }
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
}
@media (max-width: 360px) {
  .topbar-main:has(.nav-alert) .topbar-right { gap: var(--aeg-space-s1); }
  .topbar-main:has(.nav-alert) .nav-status { gap: 4px; padding-inline: 6px; }
  .topbar-main:has(.nav-alert) .topbrand__mark { width: min(100%, 60px); }
  .topbar-main:has(.nav-alert) .topbrand__short { display: none; }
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
html[data-theme='light'] .workspace-nav__item:not([data-glide-active]) {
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
.workspace-nav > .tab-glider::after {
  content: ''; position: absolute; inset: auto 19% -1px;
  height: 2px; border-radius: 4px;
  background: linear-gradient(90deg, transparent, var(--workspace-sky) 28%, var(--workspace-sky) 72%, transparent);
  box-shadow: 0 0 12px var(--workspace-sky);
}
@media (max-width: 640px) {
  .workspace-footer-mesh { inset-block-end: var(--nav-safe); height: var(--nav-size); }
  .main-content.is-immersive:not(.is-map) { margin-block-end: 0; }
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

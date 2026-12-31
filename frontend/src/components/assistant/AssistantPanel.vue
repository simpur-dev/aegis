<script setup lang="ts">
import { vGlide } from '@/utils/tabGlide'
/** 会话页与侧栏共用一份会话。所有动作只填草稿，提案的最终状态只认后台回执。 */
import { message, Alert as AAlert, Button as AButton, Input as AInput, Modal as AModal, Space as ASpace, Textarea as ATextarea } from 'ant-design-vue'
import {
  ApartmentOutlined, ArrowRightOutlined, BellOutlined, CloseOutlined, CopyOutlined, HistoryOutlined,
  DownOutlined, EditOutlined, ExperimentOutlined, FullscreenExitOutlined, FullscreenOutlined, InboxOutlined, InfoCircleOutlined, LockOutlined, MessageOutlined, PlayCircleOutlined,
  PlusOutlined, ReloadOutlined, RightOutlined, SearchOutlined, SendOutlined, SettingOutlined,
  TeamOutlined, ThunderboltOutlined, ToolOutlined, UploadOutlined, UserOutlined,
} from '@ant-design/icons-vue'
import { useMediaQuery } from '@vueuse/core'
import { computed, nextTick, onBeforeUnmount, onMounted, reactive, ref, useId, watch } from 'vue'
import type { ComponentPublicInstance } from 'vue'

import type { ActionSpecDto, ConfirmResultDto, ProposalFrame, ResultFrame } from '@/api/assistant'
import { AssistantApiError, assistantApi, assistantIdentity, CHAT_LIMITS, hasPlanSteps } from '@/api/assistant'
import { operatorSeat } from '@/api/operatorSeat'
import { pendingOverview } from './pendingOverview'
import { useAssistantContext } from './assistantContext'
import { accessProfile, enforced, isDuty, project } from '@/api/access'
import AssistantProcess from './AssistantProcess.vue'
import AssistantResult from './AssistantResult.vue'
import ResearchReceipt from './ResearchReceipt.vue'
import ReportForm from '@/components/reports/ReportForm.vue'
import AlertStack from '@/components/assistant/AlertStack.vue'
import HandlingBar from '@/components/assistant/HandlingBar.vue'
import { useAssistantCapabilities } from '@/composables/useAssistantCapabilities'
import { continuedRead, useAssistantSession } from '@/composables/useAssistantSession'
import { OVERVIEW_SOURCE_LABELS, type OverviewSource } from '@/api/overview'
import { alertSource, useAlerts } from '@/composables/useAlerts'
import { useConversationScroll } from '@/composables/useConversationScroll'
import { useConversationModel } from '@/composables/useConversationModel'
import { useHandlingSpace } from '@/composables/useHandlingSpace'
import { frameText, proposalText } from '@/utils/frameText'
import { formatOperatingTime, operatingClock } from '@/utils/clock'

const props = withDefaults(defineProps<{ mode?: 'page' | 'dock' }>(), { mode: 'page' })
const narrowViewport = useMediaQuery('(max-width: 720px)')
const compact = computed(() => props.mode === 'dock' || narrowViewport.value)
const fieldId = useId()

const {
  capabilities,
  error: capabilitiesError,
  kind: capabilitiesKind,
  loading: capabilitiesLoading,
  load: loadCapabilities,
} = useAssistantCapabilities()

// 时间线与会话号在组件外面：换菜单、换容器（页面 ↔ 抽屉）都还得接得上
const {
  frames, sentTexts, sessionId, decisions, draft, reporter, regionCode, streaming, streamError, clearTimeline, newConversation,
  pendingText, recoverableQuestion, refreshProposal, send, stopStream, handlingWarning,
  transferring, returnLabel, transferError, continueRead, returnToSource,
} = useAssistantSession()
const { turns, mainFrames, quietFrames } = useConversationModel(frames, sentTexts)

// 已处理的提案只在过程记录中保留最初的确认提醒。原始结果按需展开。
const displayTurns = computed(() => turns.value.map(turn => {
  const primary = mainFrames(turn)
  const errors = new Set(primary.flatMap(frame => frame.type === 'error' ? [frame.message.trim()] : []))
  const reviewed = primary.some(frame => frame.type === 'proposal' && decisions[frame.action_id])
  const quiet = new Set(quietFrames(turn))
  const visible = primary.filter(frame => {
    if (frame.type !== 'answer') return true
    if (reviewed) quiet.add(frame)
    return !reviewed && !errors.has(frame.text.trim())
  })
  const process = turn.frames.filter(frame => quiet.has(frame))
  const results = turn.frames.filter((frame): frame is ResultFrame => frame.type === 'result')
    .sort((a, b) => (a.step_index ?? 0) - (b.step_index ?? 0))
  // 缺参的步骤可能没有结果。不能拿唯一成功的结果覆盖整轮答复和失败原因。
  const compound = results.length > 1 || turn.frames.some(frame =>
    (frame.type === 'intent' || frame.type === 'result') && (frame.step_count ?? 0) > 1 ||
    frame.type === 'answer' && (frame.requested_steps ?? 0) > 1)
  const projectReads = turn.frames.flatMap(frame => {
    if (frame.type !== 'intent' || frame.step_status !== 'incomplete' || !frame.handoff || !frame.step_index) return []
    const { scope, question, steps } = frame.handoff
    if (typeof question !== 'string' || !question || question.length > 256 || !Number.isInteger(steps) || steps < 1 ||
        (scope === 'project' ? !isDuty.value || !accessProfile.value?.projects.length :
          scope !== 'duty' || !project.value || !accessProfile.value?.duty_role)) return []
    return [{ step: frame.step_index, target: scope, question, steps, completed: continuedRead(frame) }]
  })
  const shown = visible.map(frame => {
    if (frame.type !== 'answer' || !projectReads.some(r => r.completed)) return frame
    const text = frame.text.split('\n').map(line => {
      const index = Number(/^(\d+)\. 未完成/.exec(line)?.[1])
      const done = projectReads.find(r => r.completed && index >= r.step && index < r.step + r.steps)
      return done ? `${index}. 已在${done.target === 'project' ? '科研项目' : '值班工作区'}完成查询。` : line
    }).join('\n')
    return { ...frame, text }
  })
  return { ...turn, visible: shown, process, results, compound, projectReads, single: compound ? undefined : results[0],
    pending: compound ? undefined : pendingOverview(turn.frames) }
}))

function resultCaption(result: ResultFrame, index: number): string {
  const action = capabilities.value?.actions.find(spec => spec.action === result.action)
  const dependency = result.depends_on ? ` · 来自第 ${result.depends_on} 项` : ''
  const title = result.action === 'evidence.inspect' ? '核对处理回执'
    : result.action === 'station.list' && result.rain ? '历史降水读数'
    : result.action === 'research.query' && result.comparison ? '对比研究输入与结果' : action?.title || result.action
  return `第 ${result.step_index ?? index + 1} 项 · ${title}${dependency}`
}

function conciseAnswer(result: ResultFrame | undefined, fallback: string): string {
  if (hasPlanSteps(result)) {
    return result.text.split('\n', 1)[0] + ' · 预案参考，未执行'
  }
  return typeof result?.brief === 'string' && result.brief.trim() ? result.brief : fallback
}

function completeAnswer(result: ResultFrame | undefined, fallback: string): string {
  // answer 帧有长度上限，展开记录与复制的原文应一致。
  if (result?.evidence && typeof result.facts === 'string' && result.facts) return result.facts
  if (result?.action === 'plan.ask' && typeof result.text === 'string' && result.text) return result.text
  return fallback
}

const reportOpen = ref(false)
let followReceipt = false
const composerBox = ref<HTMLElement | null>(null)
const contextOpen = ref(false)
const showShortcuts = ref(false)
const sessionOpen = ref(false)
const sessionInfoId = useId()
const resetRequest = ref<'clear' | 'new' | null>(null)
const outstanding = computed(() => frames.value.some(frame =>
  frame.type === 'proposal' && !['cancelled', 'dismissed', 'result'].includes(decisions[frame.action_id]?.kind ?? ''),
))
const decisionPending = computed(() => Object.values(decisions).some(decision => decision.kind === 'busy'))
const catalogId = useId()
const showCatalog = ref(false)
const catalogSearch = ref<HTMLInputElement | null>(null)
const search = ref('')
const onlyAvailable = ref(false)
const reportKey = ref(0)
const replacementExample = ref('')
const hasConversation = computed(() => frames.value.length > 0 || streaming.value)
const contextId = useId()
const shortcutsId = useId()

// 抽屉「会话优先」：告警/处置收进两枚图标，点开才占空间，一次只开一块
const dockPane = ref<'alerts' | 'handling' | null>(null)
const panelRoot = ref<HTMLElement | null>(null)
const pendingAlertsOnly = ref(false)
const alertSourceFilter = ref<OverviewSource | ''>('')
const dockPaneId = useId()
const { openCards, urgentCards, urgentCount, urgentCounts, openCounts, badgeCount, urgentDrillCount, lastSyncAt, syncError, atListLimit, refresh: refreshAlerts } = useAlerts()
const { spaces, currentSpaceId, selectWarning, detail: handlingDetail, refresh: refreshHandling } = useHandlingSpace()
const { context: routeContext } = useAssistantContext()
const hiddenContext = ref('')
const selectedContext = computed(() => {
  const item = routeContext.value
  if (!item || item.id === hiddenContext.value || !capabilities.value?.actions.some(a => a.action === item.action && a.allowed)) return
  const card = item.key === 'warning' ? openCards.value.find(row => row.warning_id === item.id) : undefined
  return { ...item, title: card?.title, source: card && OVERVIEW_SOURCE_LABELS[alertSource(card)] }
})
const recentAlert = computed(() => urgentCards.value.find(card => alertSource(card) === 'field')
  ?? urgentCards.value.find(card => alertSource(card) === 'unverified') ?? urgentCards.value[0])
const drillsOnly = computed(() => badgeCount.value > 0 && openCounts.value.drill === badgeCount.value)
const pendingSources = computed(() => {
  const groups = new Map<OverviewSource, number>()
  for (const key of Object.keys(OVERVIEW_SOURCE_LABELS) as OverviewSource[]) {
    const count = urgentCounts.value[key]
    if (count) groups.set(key, count)
  }
  if (urgentDrillCount.value === urgentCount.value) {
    return [{ key: 'field', name: '现场待确认', count: groups.get('field') ?? 0 }]
  }
  return (Object.keys(OVERVIEW_SOURCE_LABELS) as OverviewSource[])
    .filter(key => groups.has(key) || key === 'field')
    .map(key => ({ key, name: OVERVIEW_SOURCE_LABELS[key], count: groups.get(key) ?? 0 }))
})
const syncClock = computed(() => lastSyncAt.value ? operatingClock(new Date(lastSyncAt.value).toISOString()) : '')
const pendingHeadline = computed(() => {
  const count = urgentCount.value
  if (!count) return lastSyncAt.value && !syncError.value ? '暂无待确认的红橙告警' : '今天想了解什么？'
  if (count === urgentDrillCount.value) return `${count} 条演练告警待确认`
  return `${count} 条红橙告警待确认`
})
const focusedPane = ref<PaneKind | null>(null)
function toggleSize(kind: PaneKind) {
  focusedPane.value = focusedPane.value === kind ? null : kind
}
watch(compact, () => { focusedPane.value = null })
const selectedWarning = computed(() => spaces.value.find(space => space.space_id === currentSpaceId.value)?.warning_id)
// 整页刷新时按预警编号恢复，近期列表外的记录也可以直接查看。
const savedWarning = handlingWarning.value
onMounted(() => {
  if (!currentSpaceId.value && savedWarning) selectWarning(savedWarning)
})
watch(selectedWarning, (warningId) => {
  if (frames.value.length && warningId) handlingWarning.value = warningId
})
// 只有明确查询成功才联动处置空间，不因选中示例、轮询或切换面板而切走当前任务。
watch(() => frames.value.at(-1), (frame) => {
  if (frame?.type !== 'result' || frame.scope === 'replay' || frame.found !== true || typeof frame.warning_id !== 'string' ||
    (frame.action !== 'warning.explain' && frame.action !== 'chain.explain')) return
  handlingWarning.value = frame.warning_id
  selectWarning(frame.warning_id)
}, { flush: 'sync' })
const dockAlertCount = badgeCount
const dockHandlingCount = computed(() => handlingDetail.value?.tasks_total ?? 0)
const canTransferTask = computed(() => !operatorSeat.value ||
  capabilities.value?.actions.find(action => action.action === 'task.transfer')?.allowed !== false)

watch(assistantIdentity, () => {
  // 本地弹层和未填入的示例与当前席位绑定，后续不能把上一人的内容送进新会话。
  reportOpen.value = false
  followReceipt = false
  reportKey.value++
  replacementExample.value = ''
  resetRequest.value = null
  sessionOpen.value = false
  contextOpen.value = false
  closeShortcuts()
  followsLatest.value = true
})

function toggleDockPane(pane: 'alerts' | 'handling'): void {
  if (pane === 'alerts') {
    pendingAlertsOnly.value = false
    alertSourceFilter.value = ''
  }
  dockPane.value = dockPane.value === pane ? null : pane
}
async function returnToChat(): Promise<void> {
  dockPane.value = null
  await nextTick()
  scrollHost.value?.focus({ preventScroll: true })
}
function focusPane(id: 'handling-bar' | 'alert-stack') {
  const element = panelRoot.value?.querySelector<HTMLElement>('[data-testid="' + id + '"]')
  const body = element?.closest<HTMLElement>('.dockpane, .side-pane__body')
  if (body) body.scrollTop = 0
  element?.focus({ preventScroll: true })
}
async function showRelatedTasks(warningId: string): Promise<void> {
  selectWarning(warningId)
  if (compact.value) dockPane.value = 'handling'
  else if (focusedPane.value) focusedPane.value = 'handling'
  await nextTick()
  focusPane('handling-bar')
}
async function showPendingAlerts(): Promise<void> {
  alertSourceFilter.value = ''
  pendingAlertsOnly.value = true
  if (compact.value) dockPane.value = 'alerts'
  else if (focusedPane.value) focusedPane.value = 'alerts'
  await nextTick()
  focusPane('alert-stack')
}
async function showSeatSetup(): Promise<void> {
  if (compact.value) dockPane.value = 'alerts'
  else if (focusedPane.value) focusedPane.value = 'alerts'
  await nextTick()
  const alerts = panelRoot.value?.querySelector<HTMLElement>('[data-testid="alert-stack"]')
  const settings = alerts?.querySelector('details.seat-settings')
  if (settings instanceof HTMLDetailsElement) settings.open = true
  const field = operatorSeat.value && needsPersonalKey.value ? 'assistant-key' : 'alert-seat'
  const input = alerts?.querySelector<HTMLInputElement>(`[data-testid="${field}"]:not(:disabled)`)
  const target = input ?? alerts
  target?.focus()
}
function focusInput(): void {
  // 横竖屏切换后，浏览器可能沿用页脚所在的滚动位置。只在用户主动回到提问时定位工作区。
  const panel = panelRoot.value
  if (panel && compact.value && props.mode === 'page') {
    const main = panel.closest<HTMLElement>('.main-content')
    if (main && main.scrollTop > 0 && panel.offsetHeight <= main.clientHeight) main.scrollTop = 0
  }
  composerBox.value?.querySelector('textarea')?.focus({ preventScroll: true })
}
defineExpose({ showPendingAlerts, focusInput })
/** 先收会话内的浮层，保留底层页面和已填写的草稿。 */
function onDockEscape(ev: KeyboardEvent): void {
  if (ev.key !== 'Escape' || ev.isComposing || reportOpen.value) return
  const root = panelRoot.value
  if (!root || root.closest('[aria-hidden="true"]')) return
  if (ev.target instanceof Element && !root.contains(ev.target)) return
  if (compact.value && dockPane.value !== null) {
    root.querySelector<HTMLButtonElement>(`[data-testid="dock-toggle-${dockPane.value}"]`)?.focus()
    dockPane.value = null
  } else if (focusedPane.value && ev.target instanceof Element && ev.target.closest('.side')) {
    root.querySelector<HTMLButtonElement>(`[data-testid="expand-${focusedPane.value}"]`)?.focus()
    focusedPane.value = null
  } else if (resetRequest.value || replacementExample.value) {
    resetRequest.value = null
    replacementExample.value = ''
    focusInput()
  } else if (contextOpen.value || sessionOpen.value) {
    contextOpen.value = sessionOpen.value = false
    focusInput()
  } else if (showCatalog.value || showShortcuts.value) {
    if (search.value) {
      search.value = ''
      catalogSearch.value?.focus()
    } else {
      closeShortcuts()
      focusInput()
    }
  } else return
  ev.stopPropagation()
}
onMounted(() => {
  window.addEventListener('keydown', onDockEscape, true)
  // 面板随抽屉首开才挂载；挂载即对账一次，徽标在展开前就是真数
  if (compact.value && isDuty.value) {
    refreshAlerts()
    refreshHandling()
  }
})
onBeforeUnmount(() => window.removeEventListener('keydown', onDockEscape, true))

const { scrollHost, followsLatest, updateScrollPosition, revealRows, jumpToLatest, withReceiptReveal } = useConversationScroll({
  frames, streaming, pendingText, dockPane, showShortcuts, compact,
})

const frameLabels = {
  meta: '会话', intent: '意图识别', status: '处理阶段', result: '数据结果',
  rejected: '未执行', error: '发生错误', done: '完成', proposal: '等待确认', answer: '回复',
}
const progressText = computed(() => {
  const frame = turns.value.at(-1)?.frames.at(-1)
  if (pendingText.value || frame === undefined || frame.type === 'done' || frame.type === 'meta') return '正在理解问题'
  if (frame.type === 'status') return frame.step_count && frame.step_index ? `第 ${frame.step_index}/${frame.step_count} 项 · ${frame.text}` : frame.text
  return frameLabels[frame.type]
})

function closeShortcuts(): void {
  showCatalog.value = showShortcuts.value = false
  search.value = ''
  onlyAvailable.value = false
}

function fillExample(text: string): void {
  if (!text) return
  dockPane.value = null
  resetRequest.value = null
  if (draft.value.trim() && draft.value !== text) {
    replacementExample.value = text
    void nextTick(() => panelRoot.value?.querySelector<HTMLButtonElement>('[data-testid="replace-draft"]')?.focus())
    return
  }
  applyExample(text)
}

function prepareProjectRead(event: SubmitEvent, question: string, turn: (typeof displayTurns.value)[number], step: number) {
  if (streaming.value || decisionPending.value || draft.value.trim()) return
  const id = isDuty.value ? new FormData(event.currentTarget as HTMLFormElement).get('project') : ''
  if (typeof id !== 'string' || (isDuty.value && !id)) return
  void continueRead(id, question, turn, step)
}

function askAboutReport(question: string) {
  followReceipt = true
  reportOpen.value = false
  fillExample(question)
}

function afterReportClose() {
  if (!followReceipt) return
  followReceipt = false
  // 弹窗关闭动画结束后再交还焦点，已有草稿时先交给用户选择。
  if (replacementExample.value) panelRoot.value?.querySelector<HTMLButtonElement>('[data-testid="replace-draft"]')?.focus()
  else focusInput()
}

function reportReceived() {
  refreshAlerts()
  refreshHandling()
}

function applyExample(text: string): void {
  draft.value = text
  replacementExample.value = ''
  closeShortcuts()
  dockPane.value = null
  void nextTick(() => {
    focusInput()
    const placeholder = sampleId.value
    if (placeholder) {
      const start = text.indexOf(placeholder)
      composerBox.value?.querySelector('textarea')?.setSelectionRange(start, start + placeholder.length)
    }
  })
}

async function copyReply(text: string): Promise<void> {
  try {
    await navigator.clipboard.writeText(text)
    message.success('回复已复制')
  } catch {
    message.info('无法访问剪贴板，请选中回复后复制。')
  }
}

function resetConversation(mode: 'clear' | 'new'): void {
  if (streaming.value || decisionPending.value) return
  if (resetRequest.value !== mode && (mode === 'new' || outstanding.value)) {
    resetRequest.value = mode
    sessionOpen.value = false
    replacementExample.value = ''
    return
  }
  if (mode === 'new') newConversation()
  else clearTimeline()
  resetRequest.value = null
  sessionOpen.value = false
  closeShortcuts()
  dockPane.value = null
  followsLatest.value = true
  void nextTick(focusInput)
}

async function toggleShortcuts(): Promise<void> {
  if (showShortcuts.value) {
    closeShortcuts()
    focusInput()
    return
  }
  dockPane.value = null
  showShortcuts.value = true
  await nextTick()
  const actions = panelRoot.value?.querySelector<HTMLElement>(`[id="${shortcutsId}"]`)
  const firstAction = actions?.querySelector<HTMLButtonElement>('.quick-task:not(:disabled)')
    ?? actions?.querySelector<HTMLButtonElement>('button:not(:disabled)')
  firstAction?.focus()
}

async function toggleCatalog(): Promise<void> {
  showCatalog.value = !showCatalog.value
  search.value = ''
  onlyAvailable.value = false
  await nextTick()
  if (scrollHost.value) scrollHost.value.scrollTop = 0
  if (showCatalog.value) catalogSearch.value?.focus({ preventScroll: true })
}

const reporterInvalid = computed(() => {
  const length = reporter.value.trim().length
  return length > 0 && (length < CHAT_LIMITS.reporter.min || length > CHAT_LIMITS.reporter.max)
})
const regionInvalid = computed(() => Boolean(regionCode.value.trim()) && !CHAT_LIMITS.region_code.pattern.test(regionCode.value.trim()))

const retryReady = computed(() => !!recoverableQuestion.value && draft.value.trim() === recoverableQuestion.value)
function recoverQuestion() {
  if (retryReady.value) submitPrompt()
  else fillExample(recoverableQuestion.value)
}

function submitPrompt(): void {
  if (sampleId.value) {
    applyExample(draft.value)
    return
  }
  if (deniedExample.value) {
    if (!enforced.value) void showSeatSetup()
    return
  }
  replacementExample.value = ''
  resetRequest.value = null
  sessionOpen.value = false
  closeShortcuts()
  dockPane.value = null
  contextOpen.value = reporterInvalid.value || regionInvalid.value
  followsLatest.value = true
  void send()
}

// 首屏先给能直接得到结果的查询。需要对象编号的操作放入可搜索的指令清单。
const QUICK_TASKS = [
  { action: 'warning.pending', title: '待确认告警', icon: InboxOutlined },
  { action: 'warning.list', title: '查询预警', icon: BellOutlined },
  { action: 'chain.list', title: '最近事件', icon: ApartmentOutlined },
  { action: 'history.query', title: '历史灾情', icon: HistoryOutlined },
  { action: 'agent.list', title: '在线智能体', icon: TeamOutlined },
  { action: 'research.query', title: '研究进展', icon: ExperimentOutlined },
  { action: 'research.start', title: '发起研究', icon: PlayCircleOutlined },
  { action: 'drill.start', title: '发起演练', icon: PlayCircleOutlined },
  { action: 'report.submit', title: '上报险情', icon: UploadOutlined },
] as const
const DOMAIN_LABELS = {
  query: '查询与解读', drill: '演练与上报', warning: '预警处置', task: '处置任务',
  notify: '通知', workflow: '流程', rule: '规则', device: '设备',
}
const ROLE_LABELS: Record<string, string> = { duty: '值班员', lead: '值班长', admin: '管理员' }

const quickTasks = computed(() => QUICK_TASKS.flatMap((task) => {
  if (!project.value && task.action === 'research.start') return []
  const spec = capabilities.value?.actions.find((action) => action.action === task.action)
  return spec ? [{ ...task, spec }] : []
}).slice(0, 6))
function commandExample(spec: ActionSpecDto): string {
  if (spec.action === 'history.query' && regionCode.value.trim() && !regionInvalid.value) {
    return spec.example.replace(/\b\d{6}\b/, regionCode.value.trim())
  }
  return spec.example
}
const hasCatalog = computed(() => (capabilities.value?.actions.length ?? 0) > quickTasks.value.length)
const catalogVisible = computed(() => hasCatalog.value && (showCatalog.value || !quickTasks.value.length))
const needsPersonalKey = computed(() => capabilities.value?.strong_auth && !capabilities.value.key_verified)
function requirement(spec: ActionSpecDto): string {
  if (!spec.allowed) return `需${roleNote(spec)}`
  return spec.needs_confirm && needsPersonalKey.value ? '需验证个人令牌' : ''
}
const deniedExample = computed(() => capabilities.value?.actions.find(
  spec => spec.example && draft.value.trim() === spec.example && requirement(spec),
))
const catalogGroups = computed(() => {
  const actions = capabilities.value?.actions ?? []
  const keyword = search.value.trim().toLowerCase()
  return Object.entries({ ...DOMAIN_LABELS, other: '其他' }).map(([domain, label]) => ({
    domain, label, items: actions.filter((spec) => {
      if (onlyAvailable.value && (!spec.example || requirement(spec))) return false
      if (domain === 'other' ? Object.hasOwn(DOMAIN_LABELS, spec.domain) : spec.domain !== domain) return false
      return !keyword || [label, spec.title, spec.action, commandExample(spec)].some(text => text.toLowerCase().includes(keyword))
    }),
  })).filter((group) => group.items.length)
})
const catalogMatches = computed(() => catalogGroups.value.flatMap(group => group.items))
function onCatalogKeydown(event: KeyboardEvent) {
  if (event.isComposing || event.keyCode === 229 || event.repeat) return
  const match = catalogMatches.value[0]
  if (event.key === 'Enter' && search.value.trim() && catalogMatches.value.length === 1 && match?.example) {
    event.preventDefault()
    fillExample(commandExample(match))
  } else if (event.key === 'ArrowDown' || event.key === 'Enter') {
    event.preventDefault()
    scrollHost.value?.querySelector<HTMLButtonElement>('.caps__action:not(:disabled)')?.focus()
  }
}
watch([search, onlyAvailable], () => {
  if (catalogVisible.value && scrollHost.value) scrollHost.value.scrollTop = 0
})
// 占位编号来自服务端示例，选中后可以直接粘贴真实编号。响应卡带来的实际编号无需再改。
const objectId = /\b(?:trc|wrn|stu|act|wfi|sug)_[a-zA-Z0-9_-]+\b/g
const sampleIds = computed(() => capabilities.value?.actions.flatMap((spec) =>
  spec.example.match(objectId) ?? [],
) ?? [])
const sampleId = computed(() => {
  const ids = draft.value.match(objectId)
  return ids?.find(id => sampleIds.value.includes(id))
})

function roleNote(spec: ActionSpecDto): string {
  if (project.value) return spec.action === 'research.start' ? '项目发起权限' : '项目权限'
  return ROLE_LABELS[spec.required_role] ?? spec.required_role
}

function actionTitle(spec: ActionSpecDto): string {
  const hint = spec.example ? `填入「${commandExample(spec)}」` : '该动作没有示例句'
  return spec.allowed ? hint : `${hint} ｜ ${spec.denied_reason || '当前席位无权限'}`
}

/**
 * Enter 发送、Shift+Enter 换行——多行输入框的通用约定。
 * 流式期间按钮点不动（antd 的 loading 让它接不到点击），键盘这条路必须自己守住：
 * 否则两轮回答会织进同一条时间线，会话号也说不清是哪一轮的。
 */
function onMessageKeydown(event: KeyboardEvent): void {
  // 输入法合成中（含选词的 Enter）不是发送意图；这里一拦，拼音和候选就没了。
  // keyCode 229 是旧 Safari 在合成期给的同一个信号。
  if (event.isComposing || event.keyCode === 229) return
  // 只有 Enter 才是"发送"：以前这里漏了键名判断，打字/退格都会被 preventDefault 并触发一轮发送
  if (event.key !== 'Enter' || event.shiftKey || narrowViewport.value) return
  event.preventDefault()
  if (streaming.value) {
    streamError.value = '上一轮还在进行中，等它回来再发下一条（要先换行用 Shift+Enter）。'
    return
  }
  submitPrompt()
}

function receiptUncertain(error: unknown): boolean {
  return error instanceof AssistantApiError && [0, 409, 500, 502, 504].includes(error.status)
}

function actOnProposal(frame: ProposalFrame, event: Event, action: (frame: ProposalFrame) => Promise<void>): Promise<void> {
  return frame.action === 'research.start' ? withReceiptReveal(event.currentTarget, () => action(frame)) : action(frame)
}

async function confirmProposal(proposal: ProposalFrame): Promise<void> {
  if (decisionFinal(proposal.action_id) || alreadyReviewed(proposal)) return
  decisions[proposal.action_id] = { kind: 'busy', operation: 'confirm' }
  const active = decisions[proposal.action_id]
  try {
    const result = await assistantApi.confirm(proposal.action_id, { actor: reporter.value.trim() || undefined })
    if (decisions[proposal.action_id] !== active) return
    if (result?.action_id !== proposal.action_id || !Object.hasOwn(CONFIRM_STATUS_LABELS, result.status)) {
      return refreshProposal(proposal)
    }
    if (result.status === 'awaiting_review') {
      // 第一票只记票、不执行：卡片不能锁上，另一名席位还要能点"确认"。
      decisions[proposal.action_id] = { kind: 'review', result }
      message.info(result.reason ?? '等待另一名席位复核')
      return
    }
    decisions[proposal.action_id] = { kind: 'result', result }
    if (result.status === 'executed') {
      if (isDuty.value) reportReceived()
    } else {
      message.warning(`确认结果：${CONFIRM_STATUS_LABELS[result.status] ?? result.status}`)
    }
  } catch (error) {
    if (decisions[proposal.action_id] !== active) return
    if (receiptUncertain(error)) return refreshProposal(proposal)
    decisions[proposal.action_id] = {
      kind: 'error',
      message: `确认请求失败：${error instanceof Error ? error.message : String(error)}`,
    }
  }
}

async function dismissProposal(proposal: ProposalFrame): Promise<void> {
  if (decisionFinal(proposal.action_id)) return
  decisions[proposal.action_id] = { kind: 'busy', operation: 'cancel' }
  const active = decisions[proposal.action_id]
  try {
    const receipt = await assistantApi.cancelProposal(proposal.action_id)
    if (decisions[proposal.action_id] !== active) return
    if (receipt?.status !== 'revoked' || receipt.action_id !== proposal.action_id) return refreshProposal(proposal)
    decisions[proposal.action_id] = { kind: 'cancelled' }
  } catch (error) {
    if (decisions[proposal.action_id] !== active) return
    if (receiptUncertain(error)) return refreshProposal(proposal)
    decisions[proposal.action_id] = {
      kind: 'error',
      message: `取消请求失败：${error instanceof Error ? error.message : String(error)}`,
    }
  }
}

/** 首次复核与最终执行分别呈现。 */
const CONFIRM_STATUS_LABELS: Record<ConfirmResultDto['status'], string> = {
  executed: '已执行',
  rejected: '已拒绝',
  expired: '已过期',
  failed: '执行失败',
  awaiting_review: '待第二人复核',
}

/** 复核第一票不是终态：确认/放弃两个按钮还要留着给另一名席位。 */
function decisionFinal(actionId: string): boolean {
  const decision = decisions[actionId]
  return !!decision && decision.kind !== 'review' && decision.kind !== 'error'
}

function decisionSettled(actionId: string): boolean {
  const state = decisions[actionId]?.kind
  return state === 'cancelled' || state === 'dismissed' || state === 'result'
}

function proposalState(actionId: string): string {
  const decision = decisions[actionId]
  if (decision?.kind === 'checking') return '核对中'
  if (decision?.kind === 'unknown') return '待核对'
  if (decision?.kind === 'busy') return decision.operation === 'confirm' ? '确认中' : '取消中'
  if (decision?.kind === 'error') return '回执待核实'
  if (decision?.kind === 'result') return CONFIRM_STATUS_LABELS[decision.result.status]
  if (decision?.kind === 'cancelled') return '已取消'
  if (decision?.kind === 'dismissed') return '已收起'
  if (decision?.kind === 'review') return '待第二人复核'
  return '待确认'
}

function decisionBusy(actionId: string, operation: 'confirm' | 'cancel'): boolean {
  const decision = decisions[actionId]
  return decision?.kind === 'busy' && decision.operation === operation
}

function proposalReviews(proposal: ProposalFrame) {
  const decision = decisions[proposal.action_id]
  return (decision?.kind === 'review' || decision?.kind === 'result' ? decision.result.reviews : undefined)
    ?? proposal.reviews ?? []
}

function alreadyReviewed(proposal: ProposalFrame): boolean {
  return !!operatorSeat.value && (proposal.review_required ?? 0) >= 2
    && proposalReviews(proposal).some(vote => vote.operator_id === operatorSeat.value)
}

/** 只从结构化业务字段取编号，避免把上报正文、提示语中的示例号当成执行回执。 */
const handleFields = [
  { key: 'trace_id', pattern: /^trc_[0-9a-f]{6,}$/, label: '链路', ask: '解释链路 ' },
  { key: 'warning_id', pattern: /^wrn_[0-9a-f]{6,24}$/, label: '预警', ask: '解释预警 ' },
  { key: 'instance_id', pattern: /^wfi_[0-9a-f]{6,}$/, label: '工单', ask: '' },
] as const
const executionHandles = computed(() => {
  const byAction = new Map<string, { id: string; label: string; ask: string }[]>()
  for (const [id, decision] of Object.entries(decisions)) {
    if (decision.kind !== 'result' || decision.result.status !== 'executed') continue
    const found = new Map<string, string>()
    function collect(value: unknown): void {
      if (!value || typeof value !== 'object' || found.size === handleFields.length) return
      for (const [key, item] of Object.entries(value)) {
        if (typeof item === 'object') collect(item)
        else if (typeof item === 'string' && !found.has(key)
          && handleFields.some(field => field.key === key && field.pattern.test(item))) found.set(key, item)
      }
    }
    collect(decision.result.result)
    byAction.set(id, handleFields.flatMap(field => {
      const handle = found.get(field.key)
      if (!handle) return []
      // 旧回执也保留原编号，但只有满足查询接口格式的链路才可追问。
      const queryable = field.key !== 'trace_id' || /^trc_[0-9a-f]{16}$/.test(handle)
      return [{ id: handle, label: field.label, ask: queryable && field.ask ? field.ask + handle : '' }]
    }))
  }
  return byAction
})

function submittedResearch(frame: ProposalFrame): unknown[] | undefined {
  const decision = decisions[frame.action_id]
  if (frame.action !== 'research.start' || decision?.kind !== 'result' || decision.result.status !== 'executed') return
  const rows = decision.result.result?.research_runs
  return Array.isArray(rows) && rows.length ? rows : undefined
}

function decisionText(actionId: string): string {
  const decision = decisions[actionId]
  if (!decision) return ''
  if (decision.kind === 'checking') return '正在核对动作状态…'
  if (decision.kind === 'unknown') return decision.message
  if (decision.kind === 'busy') return decision.operation === 'cancel' ? '正在取消提案…' : '正在提交确认…'
  if (decision.kind === 'dismissed') return '旧会话仅收起了这张卡片。实际状态以动作台账为准。'
  if (decision.kind === 'cancelled') return '后端已取消提案。'
  if (decision.kind === 'error') return decision.message
  if (decision.kind === 'review') return `复核 ${decision.result.reviews?.length ?? 1}/${decision.result.review_required ?? 2}：还需另一名席位确认（不能是同一人）`
  const result = decision.result
  const label = CONFIRM_STATUS_LABELS[result.status] ?? result.status
  if (result.status === 'executed') {
    const handles = executionHandles.value.get(actionId)
    const action = capabilities.value?.actions.find(spec => spec.action === result.action)?.title ?? result.action
    return [action, label, handles?.length ? '' : '本次回执没有关联编号，可用动作号查询详情'].filter(Boolean).join(' · ')
  }
  return `${label}：${result.reason ?? result.error ?? '后端未给出原因'}`
}

// 只有一条可移动的分界线。它的位置等于上方告警面板的高度，处置空间填满剩余高度。
const paneId = useId()
type PaneKind = 'alerts' | 'handling'
const PANE_MIN = 160
const PANE_GAP = 16
const PANE_STORAGE: Record<PaneKind, string> = {
  alerts: 'aegis.assistant.alerts-pane',
  handling: 'aegis.assistant.handling-pane',
}
const PANES: ReadonlyArray<{ kind: PaneKind; label: string }> = [
  { kind: 'alerts', label: '在案告警' },
  { kind: 'handling', label: '处置空间' },
]

function readPaneHeight(kind: PaneKind): number | null {
  try {
    const raw = localStorage.getItem(PANE_STORAGE[kind])
    if (raw === null) return null
    const value = Number(raw)
    return Number.isFinite(value) && value >= PANE_MIN ? Math.round(value) : null
  } catch {
    return null
  }
}

const sideColRef = ref<HTMLElement | null>(null)
const alertsPaneRef = ref<HTMLElement | null>(null)
const handlingPaneRef = ref<HTMLElement | null>(null)
const paneHeights = reactive<Record<PaneKind, number | null>>({
  alerts: readPaneHeight('alerts'),
  handling: readPaneHeight('handling'),
})
/** 右栏全高预算：窗口变化时跟着量，拉杆夹在 [160, 栏高−缝−160] 内。 */
const sideBudget = ref(0)
let budgetObserver: ResizeObserver | null = null

function setPaneRef(kind: PaneKind, el: Element | ComponentPublicInstance | null): void {
  const html = el instanceof HTMLElement ? el : null
  if (kind === 'alerts') alertsPaneRef.value = html
  else handlingPaneRef.value = html
}

function columnHeight(): number {
  return sideBudget.value || sideColRef.value?.clientHeight || 0
}
function paneDefault(): number {
  const col = columnHeight()
  return col > 0 ? Math.max(PANE_MIN, Math.round((col - PANE_GAP) / 2)) : 0
}
function paneMax(): number {
  return Math.max(PANE_MIN, columnHeight() - PANE_GAP - PANE_MIN)
}
function clampPane(height: number): number {
  return Math.min(paneMax(), Math.max(PANE_MIN, Math.round(height)))
}
function rememberPane(kind: PaneKind, height: number | null): void {
  paneHeights[kind] = height
  try {
    if (height === null) localStorage.removeItem(PANE_STORAGE[kind])
    else localStorage.setItem(PANE_STORAGE[kind], String(height))
  } catch {
    /* 存储不可用时只记这一屏 */
  }
}
function handlingHeight(alerts: number): number {
  return Math.max(PANE_MIN, columnHeight() - PANE_GAP - alerts)
}

function paintPair(alerts: number | null, handling: number | null): void {
  const upper = alertsPaneRef.value
  const lower = handlingPaneRef.value
  if (upper) upper.style.height = alerts === null ? '' : alerts + 'px'
  if (lower) lower.style.height = handling === null ? '' : handling + 'px'
  sideColRef.value?.querySelector('.side-pane__handle')?.setAttribute('aria-valuenow', String(alerts ?? paneDefault()))
}

function commitPair(alerts: number): void {
  const handling = handlingHeight(alerts)
  rememberPane('alerts', alerts)
  rememberPane('handling', handling)
  paintPair(alerts, handling)
}

/** 兼容旧版单边高度记忆，窗口变矮时为两块面板都留出最小高度。 */
function reconcilePanes(): void {
  const col = columnHeight()
  const { alerts, handling } = paneHeights
  if (col <= 0 || (alerts === null && handling === null)) return
  const height = clampPane(alerts ?? (col - PANE_GAP - (handling ?? 0)))
  if (alerts !== height || handling !== handlingHeight(height)) commitPair(height)
}

let dragPointer: number | null = null
let dragStartY = 0
let dragStartH = 0
let dragLastY = 0
let dragRaf = 0

function currentAlertsHeight(): number {
  return paneHeights.alerts ?? (alertsPaneRef.value?.getBoundingClientRect().height || paneDefault())
}

function writePaneHeight(): void {
  dragRaf = 0
  if (dragPointer === null) return
  const height = clampPane(dragStartH + dragLastY - dragStartY)
  paintPair(height, handlingHeight(height))
}

function onPaneHandleDown(event: PointerEvent): void {
  if (dragPointer !== null || (event.pointerType === 'mouse' && event.button !== 0)) return
  const handle = event.currentTarget as HTMLElement
  handle.setPointerCapture(event.pointerId)
  dragPointer = event.pointerId
  dragStartY = dragLastY = event.clientY
  dragStartH = currentAlertsHeight()
  handle.classList.add('is-resizing')
}

function onPaneHandleMove(event: PointerEvent): void {
  if (dragPointer !== event.pointerId) return
  dragLastY = event.clientY
  if (dragRaf === 0) dragRaf = requestAnimationFrame(writePaneHeight)
}

function onPaneHandleUp(event: PointerEvent): void {
  if (dragPointer !== event.pointerId) return
  dragPointer = null
  if (dragRaf !== 0) {
    cancelAnimationFrame(dragRaf)
    dragRaf = 0
  }
  // 仅正常松手时记住位置，触控取消、丢失捕获或拖回原位时撤销临时尺寸。
  if (event.type === 'pointerup' && event.clientY !== dragStartY) {
    commitPair(clampPane(dragStartH + event.clientY - dragStartY))
  } else {
    paintPair(paneHeights.alerts, paneHeights.handling)
  }
  const handle = event.currentTarget as HTMLElement
  handle.classList.remove('is-resizing')
  if (handle.hasPointerCapture(event.pointerId)) handle.releasePointerCapture(event.pointerId)
}

function onPaneHandleKey(event: KeyboardEvent): void {
  const current = currentAlertsHeight()
  const steps: Record<string, number> = { ArrowDown: current + 24, ArrowUp: current - 24, Home: PANE_MIN, End: paneMax() }
  const next = steps[event.key]
  if (next === undefined) return
  event.preventDefault()
  commitPair(clampPane(next))
}

function resetPane(): void {
  rememberPane('alerts', null)
  rememberPane('handling', null)
  paintPair(null, null)
}

/* 值班台默认适配首屏。列表单独滚动，拉杆可调整整台高度。 */
const DESK_MIN = 420
const DESK_STORAGE = 'aegis.assistant.desk-height'
const deskRef = ref<HTMLElement | null>(null)
const deskMin = ref(0)
const deskOverride = ref<number | null>(readDeskHeight())

function readDeskHeight(): number | null {
  try {
    const raw = localStorage.getItem(DESK_STORAGE)
    if (raw === null) return null
    const value = Number(raw)
    return Number.isFinite(value) && value >= DESK_MIN ? Math.round(value) : null
  } catch {
    return null
  }
}
/** 给两栏留出同一个首屏高度，页脚跟在值班台之后。 */
function viewportDeskHeight(): number {
  const main = document.querySelector('.main-content') as HTMLElement | null
  const el = deskRef.value
  if (main === null || el === null) return 0
  const above = el.getBoundingClientRect().top - main.getBoundingClientRect().top + main.scrollTop
  return Math.max(DESK_MIN, Math.round(main.clientHeight - above - 16))
}
function deskMax(): number {
  return Math.max(DESK_MIN, viewportDeskHeight() * 2, deskRef.value?.scrollHeight ?? 0)
}
function clampDesk(height: number): number {
  return Math.min(deskMax(), Math.max(DESK_MIN, Math.round(height)))
}
const deskStyle = computed(() => {
  if (deskOverride.value !== null) return { height: `${deskOverride.value}px`, minHeight: '0px' }
  return deskMin.value > 0 ? { height: `${deskMin.value}px` } : undefined
})
function refreshDeskGeometry(): void {
  if (compact.value) return
  sideBudget.value = sideColRef.value?.clientHeight ?? 0
  reconcilePanes()
  deskMin.value = viewportDeskHeight()
  if (deskMin.value > 0) deskRef.value?.style.setProperty('--chat-pin-h', `${deskMin.value}px`)
}
function paintDesk(height: number): void {
  const el = deskRef.value
  if (el === null) return
  el.style.height = `${height}px`
  el.style.minHeight = '0px'
  el.parentElement?.querySelector('[data-testid="desk-handle"]')?.setAttribute('aria-valuenow', String(height))
}
function commitDesk(height: number): void {
  deskOverride.value = height
  try {
    localStorage.setItem(DESK_STORAGE, String(height))
  } catch {
    /* 存储不可用时只记这一屏 */
  }
}
function resetDesk(): void {
  deskOverride.value = null
  try {
    localStorage.removeItem(DESK_STORAGE)
  } catch {
    /* 同上 */
  }
  const el = deskRef.value
  if (el === null) return
  el.style.height = deskMin.value > 0 ? `${deskMin.value}px` : ''
  el.style.minHeight = ''
  el.parentElement?.querySelector('[data-testid="desk-handle"]')?.setAttribute('aria-valuenow', String(deskMin.value || DESK_MIN))
}

let deskDragStartY = 0
let deskDragStartH = 0
let deskDragLastY = 0
let deskDragRaf = 0
let deskDragging = false
function onDeskHandleDown(ev: PointerEvent): void {
  const el = ev.currentTarget as HTMLElement
  deskDragging = true
  deskDragStartY = ev.clientY
  deskDragLastY = ev.clientY
  deskDragStartH = deskRef.value?.getBoundingClientRect().height ?? DESK_MIN
  el.setPointerCapture(ev.pointerId)
  el.classList.add('is-resizing')
}
function onDeskHandleMove(ev: PointerEvent): void {
  // 悬停的 pointermove 也进这里：没按下就写高度会把 clientY 当成台高
  if (!deskDragging) return
  deskDragLastY = ev.clientY
  if (deskDragRaf !== 0) return
  deskDragRaf = requestAnimationFrame(() => {
    deskDragRaf = 0
    paintDesk(clampDesk(deskDragStartH + (deskDragLastY - deskDragStartY)))
  })
}
function onDeskHandleUp(ev: PointerEvent): void {
  if (!deskDragging) return
  deskDragging = false
  const el = ev.currentTarget as HTMLElement
  if (deskDragRaf !== 0) {
    cancelAnimationFrame(deskDragRaf)
    deskDragRaf = 0
  }
  if (deskDragLastY !== deskDragStartY) commitDesk(clampDesk(deskDragStartH + (deskDragLastY - deskDragStartY)))
  if (el.hasPointerCapture(ev.pointerId)) el.releasePointerCapture(ev.pointerId)
  el.classList.remove('is-resizing')
}
function onDeskHandleKey(ev: KeyboardEvent): void {
  const current = deskOverride.value ?? deskRef.value?.getBoundingClientRect().height ?? (deskMin.value || DESK_MIN)
  const steps: Record<string, number> = { ArrowDown: current + 24, ArrowUp: current - 24, Home: DESK_MIN, End: deskMax() }
  const next = steps[ev.key]
  if (next === undefined) return
  ev.preventDefault()
  commitDesk(clampDesk(next))
  paintDesk(clampDesk(next))
}

onMounted(() => {
  void loadCapabilities()
  if (props.mode !== 'page') return
  refreshDeskGeometry()
  const desk = deskRef.value
  if (desk && typeof ResizeObserver !== 'undefined') {
    budgetObserver = new ResizeObserver(refreshDeskGeometry)
    budgetObserver.observe(desk)
    const main = desk.closest('.main-content')
    if (main) budgetObserver.observe(main)
  }
})
watch(compact, refreshDeskGeometry, { flush: 'post' })

onBeforeUnmount(() => {
  budgetObserver?.disconnect()
  if (dragRaf !== 0) cancelAnimationFrame(dragRaf)
  if (deskDragRaf !== 0) cancelAnimationFrame(deskDragRaf)
})
const emit = defineEmits<{ (event: 'navigate'): void }>()
</script>

<template>
  <div ref="panelRoot" class="panel" :class="[`panel--${props.mode}`, { 'panel--compact': compact, 'panel--research': project }]" data-testid="assistant-panel">
    <!-- page 模式值班台：左会话占满全高，右栏告警/处置竖排；抽屉模式 desk 退化为 contents -->
    <div
      ref="deskRef"
      class="desk"
      :style="!compact ? deskStyle : undefined"
      :data-testid="props.mode === 'page' ? 'assistant-desk' : undefined"
    >
      <div class="chat">
        <!-- 窄屏一次只展示对话、在案告警、处置空间中的一块。 -->
        <template v-if="compact && isDuty">
          <div v-glide class="dockbar" role="group" aria-label="值班工具" data-testid="dock-bar">
            <button
              type="button"
              class="dockbar__button"
              :class="{ 'is-open': dockPane === 'alerts' }"
              :aria-expanded="dockPane === 'alerts'"
              :aria-controls="dockPaneId"
              :title="`在案告警 · ${dockAlertCount} 条`"
              data-testid="dock-toggle-alerts"
              @click="toggleDockPane('alerts')"
            >
              <BellOutlined aria-hidden="true" />
              <span>{{ drillsOnly ? '演练告警' : '在案告警' }}</span>
              <span v-if="dockAlertCount > 0" class="dockbar__badge" :class="{ 'is-alert': !drillsOnly }" data-testid="dock-badge-alerts">{{ dockAlertCount }}</span>
              <RightOutlined class="dockbar__chevron" aria-hidden="true" />
            </button>
            <button
              type="button"
              class="dockbar__button"
              :class="{ 'is-open': dockPane === 'handling' }"
              :aria-expanded="dockPane === 'handling'"
              :aria-controls="dockPaneId"
              :title="`处置空间 · ${dockHandlingCount} 任务`"
              data-testid="dock-toggle-handling"
              @click="toggleDockPane('handling')"
            >
              <ToolOutlined aria-hidden="true" />
              <span>处置空间</span>
              <span v-if="dockHandlingCount > 0" class="dockbar__badge" data-testid="dock-badge-handling">{{ dockHandlingCount }}</span>
              <RightOutlined class="dockbar__chevron" aria-hidden="true" />
            </button>
          </div>
          <Transition name="dockpane">
            <div v-if="dockPane !== null" :id="dockPaneId" class="dockpane" data-testid="dock-pane">
              <AlertStack v-show="dockPane === 'alerts'" v-model:pending-only="pendingAlertsOnly" v-model:source="alertSourceFilter" :selected-warning="selectedWarning" assistant @ask="fillExample" @tasks="showRelatedTasks" />
              <HandlingBar v-show="dockPane === 'handling'" :can-transfer="canTransferTask" @request-seat="showSeatSetup" />
            </div>
          </Transition>
        </template>
        <div v-if="selectedContext && (!compact || !dockPane)" class="linked-object" data-testid="assistant-context">
          <button type="button" class="linked-object__ask" :title="selectedContext.question"
            data-testid="context-question" @click="fillExample(selectedContext.question)">
            <span class="linked-object__title">
              <strong>{{ selectedContext.source || '当前' }}{{ selectedContext.label }}</strong>
              <span>{{ selectedContext.id }}</span>
            </span>
            <span class="linked-object__action">{{ selectedContext.verb }} <ArrowRightOutlined aria-hidden="true" /></span>
          </button>
          <button type="button" class="composer__tool" aria-label="收起当前对象" @click="hiddenContext = selectedContext.id">
            <CloseOutlined aria-hidden="true" />
          </button>
        </div>
        <div v-if="returnLabel || transferError" class="read-return" role="status">
          <span v-if="transferError">{{ transferError }}</span>
          <template v-else>
            <span>{{ streaming ? '正在接续查询…' : '已切换工作范围' }}</span>
            <button type="button" data-testid="read-return" :disabled="transferring || streaming || decisionPending || !!draft.trim()"
              @click="returnToSource">{{ returnLabel }} ↗</button>
          </template>
        </div>
        <div
          v-show="!compact || dockPane === null"
          ref="scrollHost"
          class="chat__scroll"
          data-testid="timeline"
          role="region"
          aria-label="会话记录"
          tabindex="-1"
          @scroll="updateScrollPosition"
        >
        <div v-if="capabilitiesError" class="caps-error">
          <a-alert
            type="error"
            show-icon
            :data-testid="capabilitiesKind === 'unavailable' ? 'banner-unavailable' : 'banner-caps-error'"
            :message="capabilitiesKind === 'disabled' ? '此部署未启用智能助手（404）'
              : capabilitiesKind === 'unavailable' ? '助手服务暂不可用（503 / E_ASSISTANT_UNAVAILABLE）'
                : '无法获取助手指令'"
            :description="capabilitiesError"
          />
          <button class="composer__tool" type="button" :disabled="capabilitiesLoading" data-testid="caps-retry" @click="loadCapabilities">
            <ReloadOutlined aria-hidden="true" /> 重新连接
          </button>
        </div>
        <div
          v-if="!hasConversation || showShortcuts"
          class="welcome"
          :class="{ 'welcome--catalog': catalogVisible }"
          :data-testid="hasConversation ? undefined : 'timeline-empty'"
        >
          <section v-if="!hasConversation && !catalogVisible && !capabilitiesError" class="welcome__intro">
            <div v-if="isDuty && syncClock && !selectedContext && !syncError" class="welcome__sync">
              <span aria-hidden="true"></span>告警台账 · {{ syncClock }} 更新
            </div>
            <h2>{{ selectedContext ? selectedContext.title || selectedContext.verb : project ? project.name : pendingHeadline }}</h2>
            <p v-if="selectedContext">点上方「{{ selectedContext.verb }}」填入问题，确认后发送。</p>
            <p v-else-if="project">{{ project.can_start ? '可发起研究，也可以按地区、灾种或任务编号查询进展。' : '当前项目只读，可按地区、灾种或任务编号查询进展。' }}</p>
            <p v-else-if="syncError" role="status">告警同步暂停{{ lastSyncAt ? '，显示上次记录' : '' }}。<button type="button" @click="refreshAlerts()">重试</button></p>
            <p v-else-if="atListLimit" role="status">已显示 {{ openCards.length }} / {{ badgeCount }} 条在案告警，可在列表中继续加载。</p>
            <div v-else-if="urgentCount" class="welcome__sources">
              <span v-for="group in pendingSources" :key="group.key" :class="{ 'is-urgent': group.key === 'field' && group.count > 0 }">
                {{ group.name }} <b>{{ group.count }}</b> 条
              </span>
              <button type="button" data-testid="welcome-pending" @click="showPendingAlerts">查看待确认 <RightOutlined aria-hidden="true" /></button>
            </div>
            <p v-else>选择常用查询，或直接输入想了解的问题。</p>
          </section>
          <button v-if="isDuty && compact && !selectedContext && recentAlert?.warning_id && !catalogVisible && !hasConversation" type="button"
            data-testid="recent-alert" class="recent-alert" @click="fillExample('解释预警 ' + recentAlert.warning_id)">
            <span class="recent-alert__meta">
              <span>{{ OVERVIEW_SOURCE_LABELS[alertSource(recentAlert)] }} · 待确认</span>
              <time :datetime="recentAlert.created_at" title="北京时间">{{ formatOperatingTime(recentAlert.created_at) }}</time>
            </span>
            <span class="recent-alert__title">
              <strong>{{ recentAlert.title || recentAlert.region_code + ' 区域预警' }}</strong>
              <span>解读 <ArrowRightOutlined aria-hidden="true" /></span>
            </span>
          </button>
          <p v-if="capabilitiesLoading && !capabilities" role="status" class="welcome__loading">正在读取可用指令…</p>
          <section v-if="capabilities?.actions.length" :id="shortcutsId" class="welcome__actions" data-testid="caps-actions">
            <header class="welcome__head">
              <h3 v-if="catalogVisible" aria-live="polite">{{ search.trim() || onlyAvailable ? '匹配指令' : '全部指令' }} · {{ catalogMatches.length }}</h3>
              <h3 v-else>常用查询</h3>
              <button
                v-if="quickTasks.length && hasCatalog"
                type="button"
                class="welcome__disclosure"
                :aria-expanded="showCatalog"
                :aria-controls="catalogId"
                data-testid="caps-disclosure"
                @click="toggleCatalog"
              >
                {{ showCatalog ? '返回常用' : `全部指令 · ${capabilities.actions.length}` }} <RightOutlined aria-hidden="true" />
              </button>
            </header>

            <div v-if="!catalogVisible" class="welcome__grid" :class="{ 'welcome__grid--grouped': quickTasks.length === 6 && quickTasks[0].action === 'warning.pending' && quickTasks[1].action === 'warning.list' }" data-testid="quick-tasks">
              <button
                v-for="task in quickTasks"
                :key="task.action"
                type="button"
                class="quick-task"
                :data-action="task.action"
                :class="requirement(task.spec) ? 'is-denied' : 'is-available'"
                :data-testid="`action-${task.action}`"
                :disabled="!task.spec.example"
                :title="actionTitle(task.spec)"
                @click="fillExample(commandExample(task.spec))"
              >
                <span class="quick-task__icon"><component :is="task.icon" aria-hidden="true" /></span>
                <span class="quick-task__copy">
                  <strong>{{ task.title }}</strong>
                  <span v-if="!task.spec.allowed || task.spec.needs_confirm" class="quick-task__rules">
                    <span v-if="requirement(task.spec)"><LockOutlined aria-hidden="true" /> {{ requirement(task.spec) }}</span>
                    <span v-if="task.spec.needs_confirm">需确认</span>
                  </span>
                  <span v-else class="quick-task__detail">{{ commandExample(task.spec) }}</span>
                </span>
                <ArrowRightOutlined class="quick-task__arrow" aria-hidden="true" />
              </button>
            </div>

            <div v-else :id="catalogId" class="caps" data-testid="caps-catalog">
              <div class="caps__filters">
                <label class="caps__search">
                  <SearchOutlined aria-hidden="true" />
                  <input
                    ref="catalogSearch"
                    v-model="search"
                    type="search"
                    aria-label="搜索助手指令"
                    placeholder="搜索指令或示例"
                    autocomplete="off"
                    data-testid="caps-search"
                    @keydown="onCatalogKeydown"
                  />
                </label>
                <label class="caps__available">
                  <input v-model="onlyAvailable" type="checkbox" data-testid="caps-available" />
                  仅看可用
                </label>
              </div>
              <div v-if="!catalogGroups.length" role="status" class="caps__empty">
                没有匹配的指令。
                <button type="button" class="composer__tool" @click="search = ''; onlyAvailable = false; catalogSearch?.focus()">清除筛选</button>
              </div>
              <section v-for="group in catalogGroups" :key="group.domain" class="caps__group">
                <h4>{{ group.label }}</h4>
                <div class="caps__row">
                  <button
                    v-for="spec in group.items"
                    :key="spec.action"
                    type="button"
                    class="caps__action"
                    :class="requirement(spec) ? 'is-denied' : 'is-available'"
                    :data-testid="`action-${spec.action}`"
                    :disabled="!spec.example"
                    :title="actionTitle(spec)"
                    @click="fillExample(commandExample(spec))"
                  >
                    <span class="caps__label">{{ spec.title }}</span>
                    <small v-if="requirement(spec)"><LockOutlined aria-hidden="true" /> {{ requirement(spec) }}</small>
                    <small v-else-if="capabilities.dual_review_enabled && spec.dual_review">双人复核</small>
                    <small v-else-if="spec.needs_confirm">需确认</small>
                    <ArrowRightOutlined v-else aria-hidden="true" class="caps__arrow" />
                    <span v-if="search.trim() && spec.example" class="caps__example">{{ commandExample(spec) }}</span>
                  </button>
                </div>
              </section>
            </div>
          </section>
        </div>

        <!-- 会话流：按轮分组，用户在右、助手在左；答案先给，过程帧折一行 -->
        <div v-show="!showShortcuts" class="dialogue">
        <template v-for="turn in displayTurns" :key="turn.frames[0]">
          <div class="turn">
            <p v-if="turn.frames[0]?.type === 'meta' && turn.frames[0].context_reset" class="session-reset">
              上次会话已结束。可以回看历史消息，追问时请补充具体对象。
            </p>
            <div v-if="turn.userText !== null" class="turn__user">
              <button class="turn__reuse" type="button" title="重新编辑问题" aria-label="重新编辑问题" data-testid="reuse-question" @click="fillExample(turn.userText)">
                <EditOutlined aria-hidden="true" />
              </button>
              <div class="bubble-user">{{ turn.userText }}</div>
            </div>
            <div class="turn__assistant">
              <span v-if="turn.visible.length" class="reply-author"><MessageOutlined aria-hidden="true" /> AEGIS 助手</span>
              <template v-for="(frame, frameIndex) in turn.visible" :key="frameIndex">
                <!-- 提案帧渲染成待确认卡：确认/放弃在卡上，处置结果也落回这张卡 -->
                <div v-if="frame.type === 'proposal'" class="proposal" :data-state="decisions[frame.action_id]?.kind" :data-testid="`proposal-${frame.action_id}`">
                  <div class="proposal__head">
                    <span class="proposal__badge" :data-state="decisions[frame.action_id]?.kind" :data-status="proposalState(frame.action_id)">{{ submittedResearch(frame) ? '已受理' : proposalState(frame.action_id) }}</span>
                    <span class="proposal__text">{{ submittedResearch(frame) ? '研究任务' : capabilities?.actions.find(spec => spec.action === frame.action)?.title ?? frame.action }}</span>
                    <span v-if="(frame.review_required ?? 0) >= 2 && !decisionFinal(frame.action_id)" class="proposal__review" data-testid="review-progress">
                      双人复核 {{ proposalReviews(frame).length }}/{{ frame.review_required }}
                    </span>
                  </div>
                  <div v-if="submittedResearch(frame)" role="status" data-testid="decision">
                    <ResearchReceipt :rows="submittedResearch(frame)" accepted @navigate="emit('navigate')" />
                  </div>
                  <template v-else>
                    <strong class="proposal__summary">{{ frame.action === 'research.start' ? frame.args?.user_request : frame.summary || frame.action }}</strong>
                    <ul v-if="frame.preview?.targets?.length" class="proposal__targets" aria-label="影响对象">
                      <li v-for="target in frame.preview.targets" :key="`${target.kind}:${target.id}`">{{ target.label || target.id }}</li>
                    </ul>
                    <p v-if="frame.preview?.audience_count || frame.preview?.channels?.length" class="proposal__impact">
                      <span v-if="frame.preview.audience_count">影响 {{ frame.preview.audience_count }} 人</span>
                      <span v-if="frame.preview.channels?.length">通道 {{ frame.preview.channels.join('、') }}</span>
                    </p>
                    <ul v-if="frame.preview?.irreversible?.length || frame.preview?.warnings?.length" class="proposal__warnings">
                      <li v-for="(note, i) in [...(frame.preview.irreversible ?? []), ...(frame.preview.warnings ?? [])]" :key="i">{{ note }}</li>
                    </ul>
                  </template>
                  <details class="process proposal__details">
                    <summary><RightOutlined aria-hidden="true" /> 提案详情</summary>
                    <p>{{ frame.action }} · {{ proposalText(frame) }}</p>
                    <pre v-if="Object.keys(frame.args ?? {}).length">{{ JSON.stringify(frame.args, null, 2) }}</pre>
                  </details>
                  <a-space v-show="!decisionSettled(frame.action_id)" wrap size="small" class="proposal__actions">
                    <a-button
                      type="primary"
                      size="small"
                      :disabled="decisionFinal(frame.action_id) || alreadyReviewed(frame)"
                      :loading="decisionBusy(frame.action_id, 'confirm')"
                      :data-testid="`confirm-${frame.action_id}`"
                      @click="actOnProposal(frame, $event, confirmProposal)"
                    >
                      {{ (frame.review_required ?? 0) >= 2 ? '确认复核' : '确认执行' }}
                    </a-button>
                    <a-button
                      size="small"
                      :disabled="decisionFinal(frame.action_id)"
                      :loading="decisionBusy(frame.action_id, 'cancel')"
                      :data-testid="`dismiss-${frame.action_id}`"
                      @click="dismissProposal(frame)"
                    >
                      取消提案
                    </a-button>
                    <a-button
                      v-if="decisions[frame.action_id]?.kind === 'unknown'"
                      size="small"
                      :data-testid="`recheck-${frame.action_id}`"
                      @click="actOnProposal(frame, $event, refreshProposal)"
                    >
                      核对状态
                    </a-button>
                  </a-space>
                  <div v-if="!submittedResearch(frame) && decisionText(frame.action_id)" class="decision" data-testid="decision" role="status">
                    <span>{{ decisionText(frame.action_id) }}</span>
                    <template v-for="handle in executionHandles.get(frame.action_id)" :key="handle.id">
                      <button v-if="handle.ask" type="button" @click="fillExample(handle.ask)">
                        解读{{ handle.label }} {{ handle.id }} ↗
                      </button>
                      <span v-else>{{ handle.label }} {{ handle.id }}</span>
                    </template>
                  </div>
                </div>

                <!-- 回答是主回复 -->
                <div v-else-if="frame.type === 'answer'" class="frame frame--answer" :class="{ 'frame--pending': turn.pending }" :data-testid="`frame-${frame.type}`">
                  <div v-if="turn.pending" class="pending-summary" data-testid="pending-summary" aria-live="polite">
                    <div class="pending-summary__head">
                      <strong>{{ turn.pending.title }}</strong>
                      <span>共 {{ turn.pending.total }} 条</span>
                    </div>
                    <div class="pending-summary__groups">
                      <span v-for="group in turn.pending.groups" :key="group.key" :class="{ 'is-urgent': group.key === 'field' && group.value }">
                        {{ group.label }} <b>{{ group.value }}</b> 条
                      </span>
                    </div>
                    <div class="pending-summary__foot">
                      <span>截至 {{ turn.pending.at }} · 北京时间</span>
                      <button v-if="compact && turn.pending.shown" type="button" class="pending-summary__jump" data-testid="jump-results"
                        @click="revealRows">查看这 {{ turn.pending.shown }} 条 <DownOutlined aria-hidden="true" /></button>
                      <span v-else-if="turn.pending.shown < turn.pending.total">已列最近 {{ turn.pending.shown }} 条</span>
                      <button v-if="turn.pending.question && (turn.pending.regionCode || !regionCode.trim())"
                        type="button" data-testid="more-pending" :title="'填入「' + turn.pending.question + '」'"
                        @click="fillExample(turn.pending.question)">查最近 {{ turn.pending.limit }} 条 <ArrowRightOutlined aria-hidden="true" /></button>
                    </div>
                  </div>
                  <span v-else-if="frame.focus" class="body" aria-live="polite">
                    <strong class="priority-label" data-testid="priority-mode">{{ frame.focus.mode === 'model' ? '模型选项 · 本地核验' :
                      ['single', 'local'].includes(frame.focus.reason) ? '规则查证' : '已回退到规则查证' }}</strong>
                    {{ frame.text }}
                  </span>
                  <span v-else class="body" aria-live="polite">{{ conciseAnswer(turn.single, frame.text) }}</span>
                  <button class="reply-copy" type="button" aria-label="复制完整回复" title="复制完整回复" data-testid="copy-answer" @click="copyReply(completeAnswer(turn.single, frame.text))">
                    <CopyOutlined aria-hidden="true" />
                  </button>
                </div>

                <!-- 拒绝与错误是必须看见的事实，不折叠 -->
                <div v-else class="frame refusal" :data-testid="`frame-${frame.type}`">
                  <span class="kind">{{ frameLabels[frame.type] }}</span>
                  <span class="body">{{ frameText(frame) }}</span>
                  <button
                    v-if="!enforced && frame.type === 'error' && frame.code && ['E_OPERATOR_REQUIRED', 'E_OPERATOR_INVALID', 'E_OPERATOR_KEY_REQUIRED', 'E_ACTION_NOT_ALLOWED'].includes(frame.code)"
                    type="button"
                    class="composer__tool"
                    data-testid="resolve-seat"
                    @click="showSeatSetup"
                  >
                    {{ needsPersonalKey && operatorSeat ? '验证个人令牌' : '设置值班席位' }}
                  </button>
                </div>
              </template>

              <template v-if="enforced && accessProfile">
                <section v-for="read in turn.projectReads" :key="read.step" class="project-read" data-testid="project-read">
                  <strong v-if="read.completed" data-testid="continued-read">已接续 {{ read.steps }} 步 · 详情仅在原授权范围内可见</strong>
                  <template v-else>
                  <strong>第 {{ read.step }} 项{{ read.steps > 1 ? '起 · ' + read.steps + ' 步' : '' }} · 待切换至{{ read.target === 'project' ? '科研项目' : '值班' }}</strong>
                  <p>{{ read.question }}</p>
                  <small>只发送上方查询。10 分钟内可返回查看原结果。</small>
                  <form @submit.prevent="prepareProjectRead($event, read.question, turn, read.step)">
                    <select v-if="read.target === 'project'" name="project" aria-label="继续查询的科研项目" required>
                      <option value="" disabled selected>选择科研项目</option>
                      <option v-for="grant in accessProfile.projects" :key="grant.project_id" :value="grant.project_id">
                        {{ grant.name }}
                      </option>
                    </select>
                    <button type="submit" :disabled="transferring || streaming || decisionPending || !!draft.trim()">
                      {{ transferring ? '核验权限中…' : '切换并查询' }}
                    </button>
                  </form>
                  <small v-if="draft.trim()">请先处理输入框里的草稿。</small>
                  </template>
                </section>
              </template>

              <AssistantResult v-for="(result, index) in turn.results" :key="result.step_index ?? index + 1"
                :frame="result" :caption="turn.compound ? resultCaption(result, index) : undefined"
                @navigate="emit('navigate')" @ask="fillExample" @tasks="showRelatedTasks" />

              <AssistantProcess v-if="turn.process.length" :frames="turn.process" :labels="frameLabels" :actions="capabilities?.actions" />
            </div>
          </div>
        </template>

        <div v-if="pendingText" class="turn">
          <div class="turn__user">
            <div class="bubble-user" data-testid="pending-question">{{ pendingText }}</div>
          </div>
        </div>

        <!-- 流式进行中：报最新帧名，过程折叠了但"此刻在等什么"仍一眼可见 -->
        <div v-if="streaming" class="typing" role="status">
          <span class="typing__dot" aria-hidden="true" />
          <span>{{ progressText }}</span>
        </div>
        </div>
      </div>

      <div v-if="compact && dockPane" class="dock-return">
        <button type="button" class="composer__tool dock-return__button" data-testid="return-to-chat" @click="returnToChat">
          <ArrowRightOutlined aria-hidden="true" /> 返回对话
        </button>
        <span v-if="draft.trim()" class="dock-return__note">草稿已保留</span>
      </div>
      <div v-show="!compact || !dockPane" class="composer" data-testid="assistant-composer">
        <div v-if="streamError" role="status" class="error" data-testid="stream-error">
          <span>{{ streamError }}</span>
          <button v-if="recoverableQuestion && !replacementExample" type="button" class="composer__tool retry"
            data-testid="retry-stream" @click="recoverQuestion">
            {{ retryReady ? '重试原问题' : '找回原问题' }}
          </button>
          <button type="button" class="composer__tool" aria-label="关闭提示" @click="streamError = ''"><CloseOutlined aria-hidden="true" /></button>
        </div>
        <div v-if="replacementExample" class="composer__suggestion" role="group" aria-label="替换草稿">
          <span>替换当前草稿？</span>
          <button type="button" class="composer__tool" @click="replacementExample = ''; focusInput()">保留草稿</button>
          <button type="button" class="composer__tool" data-testid="replace-draft" @click="applyExample(replacementExample)">替换</button>
        </div>
        <div v-else-if="resetRequest" class="composer__suggestion" role="group" aria-label="确认清除对话">
          <span>{{ resetRequest === 'new' ? '清空记录并开始新对话？草稿会保留。' : '清空记录并保留当前上下文？' }}</span>
          <strong v-if="outstanding">未完成的提案会从本页移除，不会自动取消。</strong>
          <button type="button" class="composer__tool" @click="resetRequest = null">返回</button>
          <button type="button" class="composer__tool" data-testid="confirm-reset" :disabled="streaming || decisionPending" @click="resetConversation(resetRequest)">确认</button>
        </div>
        <div v-show="sessionOpen" :id="sessionInfoId" class="composer__session">
          <span v-if="sessionId" data-testid="session-id">会话 {{ sessionId }}</span>
          <span v-if="capabilities" data-testid="caps-ttl">
            会话保留 {{ Math.round(capabilities.session_ttl_seconds / 60) }} 分钟 ·
            提案 {{ Math.round(capabilities.confirm_ttl_seconds / 60) }} 分钟内有效 ·
            动作记录{{ capabilities.control_actions_persistent ? '已持久化' : '仅存于内存，重启即失' }}
          </span>
          <button v-if="frames.length" type="button" class="composer__tool" data-testid="clear" :disabled="streaming || decisionPending" @click="resetConversation('clear')">清空记录，保留上下文</button>
        </div>
        <div v-if="isDuty" v-show="contextOpen" :id="contextId" class="composer__context">
          <div class="composer__field">
            <label :for="`${fieldId}-reporter`">上报人</label>
            <a-input
              :id="`${fieldId}-reporter`"
              v-model:value="reporter"
              :maxlength="CHAT_LIMITS.reporter.max"
              placeholder="上报人名义"
              data-testid="field-reporter"
              :aria-invalid="reporterInvalid"
            />
          </div>
          <div class="composer__field">
            <label :for="`${fieldId}-region`">区域代码（选填）</label>
            <a-input
              :id="`${fieldId}-region`"
              v-model:value="regionCode"
              :maxlength="24"
              placeholder="如 540121"
              data-testid="field-region"
              :aria-invalid="regionInvalid"
            />
          </div>
        </div>
        <p v-if="sampleId" class="composer__hint" role="status" data-testid="sample-id-note">请先将示例编号 {{ sampleId }} 换成实际编号。</p>
        <div v-else-if="deniedExample" class="composer__suggestion" role="status" data-testid="seat-note">
          <span>{{ deniedExample.title }}{{ requirement(deniedExample) }}</span>
          <button v-if="!enforced" type="button" class="composer__tool" @click="showSeatSetup">{{ needsPersonalKey && operatorSeat ? '验证个人令牌' : '设置值班席位' }}</button>
        </div>
        <div ref="composerBox" class="composer__box">
          <a-textarea
            v-model:value="draft"
            :rows="compact ? 1 : 2"
            :auto-size="{ minRows: compact ? 1 : 2, maxRows: compact ? 3 : 5 }"
            :maxlength="CHAT_LIMITS.message.max"
            aria-label="输入你的问题或指令"
            :placeholder="hasConversation ? '继续提问或输入指令…' : project ? '查询波密最近的泥石流研究任务' : '输入问题，例如最近有哪些预警？'"
            data-testid="field-message"
            @focus="dockPane = null"
            @keydown="onMessageKeydown"
          />
          <div class="composer__meta">
            <div class="composer__tools" role="group" aria-label="消息工具">
              <button v-if="isDuty" type="button" class="composer__tool" :aria-expanded="contextOpen" :aria-controls="contextId" data-testid="toggle-context" title="设置区划和上报人" @click="contextOpen = !contextOpen; sessionOpen = false">
                <SettingOutlined aria-hidden="true" /> <span>{{ regionCode.trim() ? '区划' : '区划与上报人' }}</span><span v-if="regionCode.trim()" class="composer__region">{{ regionCode.trim() }}</span>
              </button>
              <button v-if="isDuty" type="button" class="composer__tool" data-testid="open-report" @click="reportOpen = true">
                <UploadOutlined aria-hidden="true" /> <span>人工上报</span>
              </button>
              <button v-if="hasConversation && capabilities?.actions.length" type="button" class="composer__tool" :aria-expanded="showShortcuts" :aria-controls="showShortcuts ? shortcutsId : undefined" data-testid="reopen-shortcuts" @click="toggleShortcuts">
                <ThunderboltOutlined aria-hidden="true" /> <span>指令</span>
              </button>
            </div>
            <div class="composer__actions">
              <a-button v-if="streaming" danger size="small" data-testid="stop" @click="stopStream">停止</a-button>
              <a-button v-else type="primary" data-testid="send" :class="{ 'is-empty': !draft.trim() }" :disabled="!!sampleId || !!deniedExample" @click="submitPrompt">
                <template #icon><SendOutlined aria-hidden="true" /></template>
                发送
              </a-button>
            </div>
          </div>
        </div>
        <div class="composer__foot">
          <button v-if="!enforced" type="button" class="composer__tool composer__seat" data-testid="open-seat" :title="operatorSeat || '设置值班席位'" :aria-label="operatorSeat ? `席位 ${operatorSeat}` : '设置值班席位'" @click="showSeatSetup">
            <UserOutlined aria-hidden="true" />
            <span v-if="operatorSeat">席位 {{ operatorSeat }}</span>
            <span v-else><span class="composer__seat-prefix">设置值班</span>席位</span>
          </button>
          <button type="button" class="composer__tool composer__info" :aria-controls="sessionInfoId" :aria-expanded="sessionOpen" title="会话信息与记录" aria-label="会话信息与记录" data-testid="toggle-session" @click="sessionOpen = !sessionOpen; contextOpen = false">
            <InfoCircleOutlined aria-hidden="true" />
          </button>
          <!-- 固定在工具栏内，滚动时不改变对话区可用高度。 -->
          <button v-if="frames.length && !followsLatest && !showShortcuts && !dockPane" class="jump-latest" type="button" title="回到最新回复" aria-label="回到最新回复" @click="jumpToLatest">
            <DownOutlined aria-hidden="true" /><span>回到最新回复</span>
          </button>
          <span class="composer__count" data-testid="char-count">
            <span class="composer__keys">Enter 发送，Shift+Enter 换行</span>
            <span>{{ draft.length }} / {{ CHAT_LIMITS.message.max }} 字</span>
          </span>
          <button v-if="sessionId || frames.length" class="composer__tool" type="button" data-testid="new-conversation" :disabled="streaming || decisionPending" @click="resetConversation('new')">
            <PlusOutlined aria-hidden="true" /> 新对话
          </button>
        </div>
      </div>
      </div>

      <div v-if="!compact && isDuty" ref="sideColRef" class="side" data-testid="assistant-side" :style="{ '--pane-gap': PANE_GAP + 'px' }">
        <template v-for="pane in PANES" :key="pane.kind">
          <section
            :id="paneId + '-' + pane.kind"
            :ref="(el) => setPaneRef(pane.kind, el)"
            class="side-pane"
            v-show="!focusedPane || focusedPane === pane.kind"
            :class="[`side-pane--${pane.kind}`, { 'is-full': focusedPane === pane.kind }]"
            :style="!focusedPane && paneHeights[pane.kind] !== null ? { height: `${paneHeights[pane.kind]}px` } : undefined"
            :data-testid="`${pane.kind}-pane`"
          >
            <div class="side-pane__body">
              <component
                :is="pane.kind === 'alerts' ? AlertStack : HandlingBar"
                v-bind="pane.kind === 'alerts'
                  ? { assistant: true, pendingOnly: pendingAlertsOnly, source: alertSourceFilter, selectedWarning }
                  : { canTransfer: canTransferTask }"
                @tasks="showRelatedTasks"
                @update:pending-only="pendingAlertsOnly = $event"
                @update:source="alertSourceFilter = $event"
                @ask="fillExample"
                @request-seat="showSeatSetup"
              >
                <template #size>
                  <button class="side-pane__size" type="button" :data-testid="`expand-${pane.kind}`"
                    :title="focusedPane ? '恢复分栏' : '展开' + pane.label"
                    :aria-label="focusedPane ? '恢复分栏' : '展开' + pane.label"
                    :aria-pressed="focusedPane === pane.kind" @click="toggleSize(pane.kind)">
                    <FullscreenExitOutlined v-if="focusedPane" aria-hidden="true" />
                    <FullscreenOutlined v-else aria-hidden="true" />
                  </button>
                </template>
              </component>
            </div>
          </section>
          <div
            v-if="pane.kind === 'alerts' && !focusedPane"
            class="side-pane__handle"
            role="separator"
            aria-orientation="horizontal"
            tabindex="0"
            aria-label="调整在案告警与处置空间的分界线"
            :aria-controls="paneId + '-alerts ' + paneId + '-handling'"
            title="上下拖动或按方向键调整分栏，双击恢复等高"
            :aria-valuemin="PANE_MIN"
            :aria-valuemax="paneMax()"
            :aria-valuenow="paneHeights.alerts ?? paneDefault()"
            data-testid="alerts-pane-handle"
            @pointerdown="onPaneHandleDown"
            @pointermove="onPaneHandleMove"
            @pointerup="onPaneHandleUp"
            @pointercancel="onPaneHandleUp"
            @lostpointercapture="onPaneHandleUp"
            @keydown="onPaneHandleKey"
            @dblclick="resetPane()"
          >
            <span class="side-pane__grip" aria-hidden="true"></span>
          </div>
        </template>
      </div>
    </div>

    <!-- 整页拉杆：值班台比一屏高时整页可滚，这条负责把整台高度拖回来/放出去 -->
    <div
      v-if="props.mode === 'page'"
      v-show="!compact"
      class="desk-handle"
      role="slider"
      tabindex="0"
      aria-label="拖动调整值班台整体高度（上下方向键微调，双击复位）"
      :aria-valuemin="DESK_MIN"
      :aria-valuemax="deskMax()"
      :aria-valuenow="deskOverride ?? (deskMin || DESK_MIN)"
      data-testid="desk-handle"
      @pointerdown="onDeskHandleDown"
      @pointermove="onDeskHandleMove"
      @pointerup="onDeskHandleUp"
      @pointercancel="onDeskHandleUp"
      @keydown="onDeskHandleKey"
      @dblclick="resetDesk()"
    >
      <span class="side-pane__grip" aria-hidden="true"></span>
    </div>

    <a-modal v-model:open="reportOpen" centered title="人工上报" :footer="null" width="720px" :after-close="afterReportClose" wrap-class-name="assistant-report-dialog" data-testid="report-modal">
      <ReportForm :key="reportKey" :initial-region-code="regionCode" :initial-reporter="reporter" @submitted="reportReceived">
        <template #receipt-actions="{ chain }">
          <div class="report-follow" role="group" aria-label="继续解读本次上报">
            <button v-if="chain.warning_id && /^wrn_[0-9a-f]{6,24}$/.test(chain.warning_id)" type="button" data-testid="report-ask-warning"
              @click="askAboutReport('解释预警 ' + chain.warning_id)">解读预警 <ArrowRightOutlined aria-hidden="true" /></button>
            <button v-if="/^trc_[0-9a-f]{16}$/.test(chain.trace_id)" type="button" data-testid="report-ask-chain"
              @click="askAboutReport('解释链路 ' + chain.trace_id)">解读链路 <ArrowRightOutlined aria-hidden="true" /></button>
          </div>
        </template>
      </ReportForm>
    </a-modal>
  </div>
</template>

<style scoped>
.panel {
  --assistant-surface: var(--aeg-color-overview-panel);
  --assistant-card-base: var(--aeg-color-overview-tile);
  --assistant-card-top: var(--aeg-color-card);
  --assistant-card-fill: linear-gradient(120deg, color-mix(in srgb, var(--assistant-card-base) 93%, var(--assistant-accent)), var(--assistant-card-base) 76%);
  --assistant-wash: radial-gradient(ellipse at 8% 0, color-mix(in srgb, var(--assistant-accent) 10%, transparent), transparent 58%), var(--assistant-surface);
  --assistant-field: var(--aeg-color-card);
  --assistant-edge: var(--aeg-color-border-surface);
  --assistant-field-edge: color-mix(in srgb, var(--assistant-edge) 76%, var(--aeg-color-command-line));
  --assistant-copy: var(--aeg-color-text-secondary);
  --assistant-reply: var(--assistant-card-base);
  --assistant-message: var(--aeg-color-command-selected);
  --assistant-message-edge: var(--aeg-color-command-line);
  --assistant-accent: var(--aeg-color-masthead-tab);
  --assistant-max: 800px;
  --assistant-gutter: clamp(16px, 4cqi, 36px);
  display: flex;
  flex-direction: column;
  gap: var(--aeg-space-s3);
  min-height: 0;
}
html[data-theme='dark'] .panel {
  --assistant-card-base: color-mix(in srgb, var(--aeg-color-overview-tile) 94%, var(--aeg-color-text));
  --assistant-card-top: color-mix(in srgb, var(--aeg-color-overview-tile) 86%, var(--aeg-color-text));
  --assistant-field: color-mix(in srgb, var(--aeg-color-overview-tile) 90%, var(--aeg-color-text));
  --assistant-field-edge: color-mix(in srgb, var(--assistant-edge) 70%, var(--aeg-color-text));
  --assistant-copy: color-mix(in srgb, var(--aeg-color-text-secondary) 68%, var(--aeg-color-text));
  --assistant-message: color-mix(in srgb, var(--aeg-color-command-selected) 76%, var(--assistant-surface));
  --assistant-message-edge: color-mix(in srgb, var(--aeg-color-overview-accent) 50%, var(--aeg-color-command-line));
}
.panel :is(button, summary):focus-visible {
  outline: 2px solid var(--assistant-accent);
  outline-offset: -2px;
}
.panel--page {
  width: 100%;
  flex: 1;
  min-height: 380px;
  gap: var(--aeg-space-s4);
}

.panel--page:not(.panel--compact) .desk {
  display: grid;
  flex: none;
  min-height: 0;
  grid-template-columns: minmax(0, 1fr) clamp(316px, 32%, 480px);
  grid-template-rows: minmax(0, 1fr);
  gap: var(--aeg-space-s4);
}
.panel--page.panel--research:not(.panel--compact) .desk {
  grid-template-columns: minmax(0, 1fr);
  width: min(100%, 1060px);
  margin-inline: auto;
}
.panel--compact .desk {
  display: contents;
}
.side {
  display: flex;
  flex-direction: column;
  min-height: 0;
  min-width: 0;
}
/* 默认各占一半（栏高减缝再对半）；拉杆落地后由内联高度接管 */
.side-pane {
  flex: none;
  height: calc((100% - var(--pane-gap)) / 2);
  min-height: 160px;
  max-height: 100%;
  display: flex;
  flex-direction: column;
  background: var(--assistant-wash);
  border: 1px solid var(--assistant-edge);
  border-radius: var(--aeg-radius-lg);
  overflow: hidden;
  /* 与驾驶舱同一口径：自成合成层，面板内滚动只动纹理，不重栅整页 */
  transform: translateZ(0);
}
.side-pane.is-full { height: 100%; }
.side-pane__size {
  border: 1px solid var(--assistant-edge);
  display: grid;
  place-content: center;
  flex: none;
  width: 32px;
  height: 32px;
  border-radius: var(--aeg-radius-sm);
  font-size: 15px;
  color: var(--assistant-copy);
  background: var(--assistant-card-base);
  cursor: pointer;
}
.side-pane__size:is(:hover, [aria-pressed='true']) {
  color: var(--assistant-accent);
  border-color: currentColor;
}
.side-pane__body {
  flex: 1;
  min-height: 0;
  overflow-y: auto;
  overscroll-behavior: contain;
  scroll-padding-top: 56px;
}
/* 面板自己就是卡片面：里面两个组件在抽屉模式自带的那层边框/底色在这里脱掉，避免卡中卡 */
.side-pane--alerts :deep(.alerts) {
  border: none;
  border-radius: 0;
  background: transparent;
}
.side-pane--handling :deep(.handling) {
  border: none;
  background: transparent;
}
.side-pane :deep(:is(.alerts__title, .handling__title)) {
  font-size: var(--aeg-font-md);
}
.side-pane :deep(:is(.alerts__bar, .handling__bar)) {
  position: sticky;
  top: 0;
  z-index: 1;
  padding: 10px var(--aeg-space-s3) 8px;
  margin: calc(-1 * var(--aeg-space-s3)) calc(-1 * var(--aeg-space-s3)) 0;
  background: linear-gradient(100deg, color-mix(in srgb, var(--assistant-accent) 7%, var(--assistant-surface)), var(--assistant-surface));
  border-bottom: 1px solid var(--assistant-edge);
}
.side-pane--handling :deep(.handling__tasks) {
  max-height: none;
}
.side-pane__handle {
  flex: 0 0 var(--pane-gap);
  user-select: none;
  border-radius: var(--aeg-radius-sm);
  display: flex;
  align-items: center;
  justify-content: center;
  cursor: row-resize;
  touch-action: none;
  background: transparent;
  transition: background-color var(--aeg-motion-base) ease;
}
.side-pane__handle:hover,
.side-pane__handle:focus-visible,
.side-pane__handle.is-resizing {
  background: var(--aeg-color-brand-soft);
}
.side-pane__handle:is(:hover, :focus-visible, .is-resizing) .side-pane__grip {
  background: var(--assistant-accent);
  box-shadow: 0 0 8px color-mix(in srgb, var(--assistant-accent) 55%, transparent);
}
.side-pane__handle:focus-visible {
  outline: 2px solid var(--aeg-color-brand);
  outline-offset: -2px;
}
.side-pane__grip {
  width: 36px;
  height: 3px;
  border-radius: var(--aeg-radius-pill);
  background: var(--aeg-color-border-strong);
}
/* 整页拉杆：与板拉杆同一族 affordance，横贯值班台底边 */
.desk-handle {
  flex: none;
  height: 14px;
  display: flex;
  align-items: center;
  justify-content: center;
  cursor: row-resize;
  touch-action: none;
  border: 1px solid var(--aeg-color-border-subtle);
  border-radius: var(--aeg-radius-sm);
  background: var(--aeg-color-alter);
  transition: background-color var(--aeg-motion-base) ease;
}
.desk-handle:hover,
.desk-handle:focus-visible,
.desk-handle.is-resizing {
  background: var(--aeg-color-brand-soft);
}
.desk-handle:focus-visible {
  outline: 2px solid var(--aeg-color-brand);
  outline-offset: -2px;
}

.panel--dock {
  height: 100%;
  background: var(--assistant-surface);
}
.panel--compact {
  --assistant-gutter: var(--aeg-space-s3);
}
.panel--page.panel--compact {
  flex: none;
  height: clamp(400px, calc(100dvh - 228px - var(--aeg-bottom-nav-height, 0px)), 780px);
}
@media (max-width: 640px) {
  .panel--page.panel--compact {
    flex: 1 0 360px;
    height: auto;
    min-height: 0;
  }
}
.chat {
  min-width: 0;
  min-height: 0;
  width: 100%;
  container: assistant-chat / inline-size;
  display: flex;
  flex-direction: column;
  background: var(--assistant-wash);
  border: 1px solid var(--assistant-edge);
  border-radius: var(--aeg-radius-lg);
  box-shadow: inset 0 1px 0 var(--aeg-color-glass-border), var(--aeg-shadow-sm);
  overflow: hidden;
}
.panel--compact .chat {
  flex: 1;
}
.panel--dock .chat {
  border: none;
  border-radius: 0;
  background: transparent;
  box-shadow: none;
}
.panel--page:not(.panel--compact) .chat {
  position: sticky;
  top: var(--aeg-space-s4);
  align-self: start;
  height: min(100%, var(--chat-pin-h, 100%));
}
@supports (backdrop-filter: blur(14px)) {
  @media (prefers-reduced-transparency: no-preference) {
    html:not([data-theme='dark']) .panel--page .chat {
      background: color-mix(in srgb, var(--assistant-surface) 86%, transparent);
      backdrop-filter: blur(14px) saturate(125%);
    }
  }
}
.chat__scroll {
  container: assistant-timeline / size;
  display: flex;
  flex: 1;
  flex-direction: column;
  gap: var(--aeg-space-s4);
  min-height: 0;
  overflow-y: auto;
  overscroll-behavior: contain;
  scroll-padding-block: var(--aeg-space-s3);
  padding: var(--aeg-space-s5) var(--assistant-gutter);
  scrollbar-width: thin;
}
.panel--compact .chat__scroll {
  padding-block: var(--aeg-space-s3);
}
.dockbar {
  flex: none;
  display: grid;
  grid-template-columns: repeat(2, minmax(0, 1fr));
  gap: var(--aeg-space-s1);
  padding: var(--aeg-space-s1) var(--aeg-space-s2);
  border-bottom: 1px solid var(--assistant-edge);
  background: color-mix(in srgb, var(--assistant-card-base) 62%, transparent);
}
.dockbar__button {
  display: inline-flex;
  align-items: center;
  gap: var(--aeg-space-s1);
  min-width: 0;
  min-height: 40px;
  padding: 0 var(--aeg-space-s2);
  border: 1px solid transparent;
  border-radius: var(--aeg-radius-md);
  background: transparent;
  color: var(--aeg-color-text);
  font-size: var(--aeg-font-sm);
  font-weight: var(--aeg-weight-semibold);
  white-space: nowrap;
  cursor: pointer;
  transition: border-color var(--aeg-motion-base), background-color var(--aeg-motion-base);
}
.dockbar__button > :first-child {
  color: var(--aeg-color-overview-accent);
  font-size: var(--aeg-font-md);
}
.dockbar__button:is(:hover, .is-open) {
  background: var(--assistant-message);
  border-color: var(--assistant-message-edge);
}
.dockbar__chevron {
  margin-left: auto;
  color: var(--aeg-color-text-secondary);
  font-size: var(--aeg-font-xs);
}
.dockbar__button.is-open .dockbar__chevron { transform: rotate(90deg); }
.dockbar__badge {
  min-width: 16px;
  padding: 0 var(--aeg-space-s1);
  border-radius: var(--aeg-radius-pill);
  background: var(--aeg-color-brand-soft);
  color: var(--aeg-color-text);
  font-size: var(--aeg-font-xs);
  line-height: 16px;
  text-align: center;
  font-variant-numeric: tabular-nums;
}
.dockbar__badge.is-alert {
  background: var(--aeg-tag-red-bg);
  color: var(--aeg-tag-red-text);
  box-shadow: inset 0 0 0 1px var(--aeg-tag-red-line);
}
.dockpane {
  flex: 1 1 auto;
  min-height: 0;
  overscroll-behavior: contain;
  overflow-y: auto;
  padding: var(--aeg-space-s2) var(--aeg-space-s3);
}
.dockpane :deep(.handling__tasks) { max-height: none; }
.dock-return {
  flex: none;
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 8px;
  padding: 4px 12px;
  border-top: 1px solid var(--assistant-edge);
  background: var(--assistant-surface);
}
.dock-return .dock-return__button { min-height: 40px; color: var(--aeg-color-overview-accent); }
.dock-return__button .anticon { transform: rotate(180deg); }
.dock-return__note { font-size: var(--aeg-font-sm); color: var(--assistant-copy); }
.dockpane-enter-active {
  animation: dockpane-in var(--aeg-motion-base) ease;
}
.dockpane-leave-active {
  animation: dockpane-in var(--aeg-motion-base) ease reverse;
}
@keyframes dockpane-in {
  from {
    opacity: 0;
    transform: translateY(-8px);
  }
  to {
    opacity: 1;
    transform: translateY(0);
  }
}
.welcome,
.dialogue,
.caps-error {
  width: min(100%, var(--assistant-max));
  min-width: 0;
  flex: none;
  margin-inline: auto;
}
.welcome {
  display: grid;
  gap: clamp(20px, 4cqi, 32px);
}
.welcome[data-testid='timeline-empty']:not(.welcome--catalog) {
  margin-block: auto;
}
.welcome--catalog { grid-template-columns: minmax(0, 1fr); }
.welcome__intro {
  position: relative;
  isolation: isolate;
  padding: 12px 0;
  text-wrap: pretty;
}
.welcome__intro button {
  background: transparent;
  border: 0;
  color: var(--aeg-color-overview-accent);
  cursor: pointer;
}
.welcome__intro::after {
  position: absolute;
  z-index: -1;
  inset: 0 -3% 0 50%;
  background: url('/backgrounds/assistant-heading-radar.webp') right center / 100% auto no-repeat;
  mask-image: linear-gradient(90deg, transparent, black 42%);
  opacity: .86;
  content: '';
}
.welcome__intro h2,
.welcome__head h3 {
  margin: 0;
  color: var(--aeg-color-text);
  font-weight: var(--aeg-weight-semibold);
}
.welcome__sync {
  display: flex;
  align-items: center;
  gap: 8px;
  margin-bottom: 9px;
  font-variant-numeric: tabular-nums;
  font-size: 13px;
  color: var(--assistant-copy);
}
.welcome__sync > span {
  width: 6px;
  height: 6px;
  background: var(--assistant-accent);
  box-shadow: 0 0 9px var(--assistant-accent);
  border-radius: 50%;
}
.welcome__sources {
  margin-top: 4px;
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  gap: 0 15px;
  color: var(--assistant-copy);
  font-size: 14px;
  font-variant-numeric: tabular-nums;
}
.welcome__sources .is-urgent { color: var(--aeg-risk-text-1); }
.welcome__sources button {
  display: inline-flex;
  align-items: center;
  gap: 5px;
  padding-inline: 0;
  min-height: 34px;
  font-size: 13px;
  font-weight: 600;
}
.welcome__sources button:hover { text-decoration: underline; }
.welcome__sources button .anticon { font-size: 10px; }
.welcome__intro h2 {
  overflow-wrap: anywhere;
  font-size: clamp(22px, 3.6cqi, 30px);
  line-height: var(--aeg-lh-snug);
}
.welcome__intro p {
  font-size: var(--aeg-font-base);
  line-height: var(--aeg-lh-relaxed);
  color: var(--assistant-copy);
  margin: var(--aeg-space-s2) 0 0;
}
.welcome__head {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: var(--aeg-space-s2);
  margin-bottom: var(--aeg-space-s2);
}
.welcome__head h3 { font-size: var(--aeg-font-base); }
.recent-alert {
  display: grid;
  width: 100%;
  min-width: 0;
  gap: 6px;
  padding: 12px 14px;
  text-align: left;
  border: 1px solid var(--assistant-edge);
  border-radius: 14px;
  color: var(--aeg-color-text);
  background: var(--assistant-card-base);
  cursor: pointer;
}
.recent-alert:hover { border-color: var(--assistant-accent); }
.recent-alert__meta, .recent-alert__title {
  display: flex;
  align-items: baseline;
  justify-content: space-between;
  gap: 6px;
  font-size: 14px;
  line-height: 1.5;
}
.recent-alert__meta { color: var(--assistant-copy); font-size: 12px; }
.recent-alert__meta > span { color: var(--aeg-tag-orange-text); }
.recent-alert__title > span { flex: none; color: var(--assistant-accent); font-size: 13px; }
.recent-alert__title strong { overflow-wrap: anywhere; }
.welcome__disclosure {
  display: inline-flex;
  align-items: center;
  gap: var(--aeg-space-s1);
  min-height: 36px;
  padding: 0 var(--aeg-space-s1);
  border: 0;
  background: transparent;
  color: var(--assistant-accent);
  cursor: pointer;
  font-size: var(--aeg-font-base);
}
.welcome__disclosure :deep(svg) { font-size: var(--aeg-font-xs); }
.welcome__disclosure[aria-expanded='true'] :deep(svg) {
  transform: rotate(180deg);
}
.welcome__grid {
  display: grid;
  grid-template-columns: repeat(2, minmax(0, 1fr));
  gap: var(--aeg-space-s3);
}
.quick-task {
  display: flex;
  align-items: center;
  gap: var(--aeg-space-s3);
  min-width: 0;
  --task-accent: var(--assistant-accent);
  min-height: 84px;
  padding: var(--aeg-space-s3) var(--aeg-space-s4);
  border: 1px solid color-mix(in srgb, var(--task-accent) 24%, var(--assistant-edge));
  border-radius: var(--aeg-radius-lg);
  background: linear-gradient(116deg, color-mix(in srgb, var(--task-accent) 9%, var(--assistant-card-base)), var(--assistant-card-base) 84%);
  box-shadow: inset 0 1px 0 var(--aeg-color-glass-border), var(--aeg-shadow-sm);
  color: var(--aeg-color-text);
  text-align: left;
  cursor: pointer;
  transition: border-color var(--aeg-motion-base), background-color var(--aeg-motion-base);
}
.quick-task[data-action="warning.pending"] { --task-accent: var(--aeg-tag-orange-text); }
.quick-task[data-action="chain.list"], .quick-task[data-action="research.query"] { --task-accent: var(--aeg-risk-text-4); }
.quick-task[data-action="history.query"], .quick-task[data-action="agent.list"] { --task-accent: var(--aeg-color-status-success); }
.quick-task__icon {
  display: grid;
  place-items: center;
  flex: none;
  width: 36px;
  height: 36px;
  border-radius: 11px;
  background: color-mix(in srgb, var(--task-accent) 12%, var(--assistant-surface));
  color: var(--task-accent);
  border: 1px solid color-mix(in srgb, var(--task-accent) 27%, transparent);
  box-shadow: 0 3px 14px color-mix(in srgb, var(--task-accent) 10%, transparent);
  font-size: var(--aeg-font-lg);
}
.quick-task__arrow {
  margin-left: auto;
  color: var(--assistant-copy);
  font-size: var(--aeg-font-base);
}
.quick-task:hover:not(:disabled) {
  border-color: var(--task-accent);
  box-shadow: inset 0 0 20px color-mix(in srgb, var(--task-accent) 10%, transparent), var(--aeg-shadow-sm);
}
@media (prefers-reduced-motion: no-preference) and (hover: hover) {
  .quick-task__arrow { transition: transform var(--aeg-motion-base); }
  .quick-task:hover:not(:disabled) .quick-task__arrow { transform: translateX(3px); }
}
.quick-task:disabled, .caps__action:disabled { opacity: 0.65; cursor: not-allowed; }
.quick-task__copy {
  display: grid;
  gap: var(--aeg-space-s1);
  min-width: 0;
}
.quick-task__copy strong {
  font-size: var(--aeg-font-md);
  font-weight: var(--aeg-weight-semibold);
}
.quick-task__detail,
.quick-task__rules {
  color: var(--assistant-copy);
  font-size: var(--aeg-font-sm);
  overflow-wrap: anywhere;
}
.quick-task__rules {
  display: flex;
  flex-wrap: wrap;
  gap: var(--aeg-space-s1);
}
.caps {
  display: grid;
  gap: var(--aeg-space-s4);
  min-width: 0;
}
.caps__filters,
.caps__search,
.caps__available {
  display: flex;
  align-items: center;
  gap: var(--aeg-space-s2);
}
.caps__filters {
  position: sticky;
  top: 0;
  z-index: 1;
  padding-block: 5px;
  background: var(--assistant-surface);
  justify-content: space-between;
  min-width: 0;
}
.caps__search {
  flex: 1;
  min-width: 0;
  padding-inline: var(--aeg-space-s3);
  border: 1px solid var(--assistant-field-edge);
  border-radius: var(--aeg-radius-md);
  background: var(--assistant-field);
  color: var(--assistant-copy);
}
.caps__search:focus-within { border-color: var(--assistant-accent); }
.caps__search input {
  width: 100%;
  min-width: 0;
  height: 40px;
  font-size: var(--aeg-font-md);
  color: var(--aeg-color-text);
  border: 0;
  box-shadow: none;
  outline: 0;
  background: transparent;
}
.caps__search input::placeholder { color: var(--assistant-copy); }
.caps__available {
  flex: none;
  font-size: var(--aeg-font-base);
  cursor: pointer;
  min-height: 40px;
}
.caps__available input {
  width: 16px;
  height: 16px;
  accent-color: var(--assistant-accent);
}
.caps__empty, .welcome__loading {
  color: var(--assistant-copy);
  font-size: var(--aeg-font-base);
  margin: 0;
}
.caps__group h4 {
  margin: 0 0 var(--aeg-space-s2);
  font-size: var(--aeg-font-base);
  color: var(--assistant-copy);
}
.caps__row {
  display: grid;
  grid-template-columns: repeat(auto-fit, minmax(min(100%, 282px), 1fr));
  gap: 1px;
  border: 1px solid var(--assistant-edge);
  border-radius: var(--aeg-radius-lg);
  background: var(--assistant-edge);
  overflow: clip;
}
.caps__action {
  display: grid;
  grid-template-columns: minmax(0, 1fr) auto;
  align-items: center;
  gap: 3px 10px;
  min-width: 0;
  min-height: 46px;
  padding: 10px 14px;
  scroll-margin-block-start: 56px;
  border: 0;
  background: var(--assistant-card-base);
  color: var(--aeg-color-text);
  font-size: var(--aeg-font-base);
  text-align: left;
  overflow-wrap: anywhere;
  cursor: pointer;
}
.caps__action:last-child:nth-child(odd) { grid-column: 1 / -1; }
.caps__action:is(:hover, :focus-visible):not(:disabled) { background: var(--assistant-card-top); }
.caps__action small, .caps__example { color: var(--assistant-copy); font-size: var(--aeg-font-sm); }
.caps__action small { white-space: nowrap; }
.caps__example { grid-column: 1 / -1; }
.caps__arrow { color: var(--assistant-accent); }
.dialogue, .turn {
  display: flex;
  flex-direction: column;
  min-width: 0;
  gap: var(--aeg-space-s3);
}
.dialogue { gap: var(--aeg-space-s5); }
.dialogue:empty { display: none; }
.session-reset {
  align-self: center;
  margin: 0;
  color: var(--aeg-color-text-secondary);
  font-size: var(--aeg-font-xs);
}
.turn__user {
  display: flex;
  align-items: center;
  align-self: flex-end;
  gap: var(--aeg-space-s1);
  min-width: 0;
  max-width: 92%;
}
.turn__reuse, .reply-copy {
  display: inline-grid;
  flex: none;
  place-items: center;
  width: 32px;
  height: 32px;
  padding: 0;
  border: 0;
  border-radius: var(--aeg-radius-md);
  background: transparent;
  color: var(--assistant-copy);
  font-size: var(--aeg-font-base);
  cursor: pointer;
}
.turn__reuse:hover, .reply-copy:hover {
  color: var(--aeg-color-text);
  background: var(--aeg-color-brand-soft);
}
.bubble-user {
  min-width: 0;
  max-width: 100%;
  background: var(--assistant-message);
  border: 1px solid var(--assistant-message-edge);
  border-radius: var(--aeg-radius-lg);
  border-bottom-right-radius: var(--aeg-radius-sm);
  padding: 10px 15px;
  color: var(--aeg-color-text);
  font-size: var(--aeg-font-md);
  line-height: var(--aeg-lh-relaxed);
  white-space: pre-wrap;
  overflow-wrap: anywhere;
}
.turn__assistant {
  display: flex;
  flex-direction: column;
  gap: var(--aeg-space-s2);
  max-width: 96%;
}
.reply-author {
  display: flex;
  align-items: center;
  gap: 8px;
  color: var(--aeg-color-text-secondary);
  font-size: var(--aeg-font-sm);
  font-weight: var(--aeg-weight-semibold);
}
.reply-author .anticon { color: var(--assistant-accent); font-size: var(--aeg-font-md); }
.frame {
  display: flex;
  gap: var(--aeg-space-s2);
  align-items: baseline;
  padding: 2px 0;
  font-size: var(--aeg-font-sm);
}
.frame .kind {
  flex: none;
  color: var(--aeg-color-text-secondary);
  font-family: var(--aeg-font-mono);
  font-size: var(--aeg-font-xs);
  line-height: 16px;
  background: var(--aeg-color-sunken);
  border: 1px solid var(--aeg-color-border-subtle);
  border-radius: var(--aeg-radius-pill);
  padding: 0 var(--aeg-space-s2);
}
.frame .body {
  min-width: 0;
  color: var(--aeg-color-text-secondary);
  overflow-wrap: anywhere;
}
.project-read {
  padding: 10px 14px;
  border-radius: 12px;
  border: 1px solid var(--aeg-color-brand-line);
  background: var(--aeg-color-brand-soft);
  line-height: 1.6;
  overflow-wrap: anywhere;
}
.project-read strong { color: var(--aeg-color-overview-accent); font-weight: 600; }
.read-return { display: flex; flex-wrap: wrap; align-items: center; justify-content: space-between; gap: 6px; flex: none;
  padding: 6px 12px; font-size: 13px; background: var(--aeg-color-brand-soft); }
.read-return button { color: var(--aeg-color-overview-accent); font-weight: 600; background: transparent; min-height: 36px;
  border: none; cursor: pointer; padding: 4px 8px; }
.read-return button:disabled { opacity: .6; cursor: default; }
.project-read p { margin: 8px 0 2px; }
.project-read form { display: flex; align-items: stretch; gap: 8px; margin: 8px 0 0; flex-wrap: wrap; }
.project-read select { flex: 1 1 8em; min-width: 0; background: var(--assistant-surface); }
.project-read button { background: linear-gradient(115deg,#55e0ee,#7eb5ff); font-weight: 650; color: #052343; min-height: 42px; }
.project-read button, .project-read select {
  padding: 9px 12px;
  max-width: 100%;
  border-radius: 10px;
  border: 1px solid var(--aeg-color-brand-line);
  cursor: pointer;
}
.project-read select { color: inherit; min-height: 42px; }
.project-read button:disabled { opacity: .6; cursor: default; }
.frame--answer {
  align-self: flex-start;
  align-items: flex-start;
  max-width: 100%;
  min-width: 0;
  padding: var(--aeg-space-s3) var(--aeg-space-s2) var(--aeg-space-s3) var(--aeg-space-s4);
  border: 1px solid var(--assistant-edge);
  border-start-start-radius: var(--aeg-radius-sm);
  border-start-end-radius: var(--aeg-radius-lg);
  border-end-end-radius: var(--aeg-radius-lg);
  border-end-start-radius: var(--aeg-radius-lg);
  background: var(--assistant-reply);
  box-shadow: inset 0 1px 0 var(--aeg-color-glass-border);
}
.frame--answer .body {
  color: var(--aeg-color-text);
  font-size: 16px;
  line-height: 1.65;
  white-space: pre-wrap;
  text-wrap: pretty;
  max-width: 76ch;
}
.priority-label {
  display: block;
  color: var(--aeg-color-overview-accent);
  font-size: 0.86em;
  font-weight: 650;
  margin-bottom: 4px;
}
.frame--pending {
  position: relative;
  width: 100%;
  background: linear-gradient(115deg, color-mix(in srgb, var(--assistant-accent) 9%, var(--assistant-reply)), var(--assistant-reply) 85%);
}
.frame--pending .reply-copy { position: absolute; top: 10px; right: 8px; }
.pending-summary { flex: 1; min-width: 0; display: grid; gap: 8px; font-variant-numeric: tabular-nums; }
.pending-summary__head, .pending-summary__groups, .pending-summary__foot {
  display: flex;
  align-items: center;
  flex-wrap: wrap;
  gap: 3px 14px;
}
.pending-summary__head { padding-inline-end: 32px; font-size: 15px; }
.pending-summary__head strong { overflow-wrap: anywhere; }
.pending-summary__head > span { color: var(--assistant-accent); font-weight: 600; }
.pending-summary__groups > span { font-size: 14px; white-space: nowrap; }
.pending-summary__groups b { font-size: 20px; line-height: 1.2; }
.pending-summary__groups .is-urgent { color: var(--aeg-risk-text-1); }
.pending-summary__foot { color: var(--assistant-copy); font-size: 12px; }
.pending-summary__foot button {
  cursor: pointer;
  padding: 0 3px;
  font: inherit;
  font-size: 13px;
  min-height: 32px;
  background: none;
  border: 0;
  color: var(--assistant-accent);
  margin-inline-start: auto;
}
.pending-summary__foot .pending-summary__jump { margin-inline-start: 0; }
.pending-summary__foot:has(.pending-summary__jump) > span:first-child { flex-basis: 100%; }
.pending-summary__foot button:hover { text-decoration: underline; }
@container assistant-chat (min-width: 585px) {
  .frame--pending { padding-block: 9px; }
  .pending-summary { grid-template-columns: 1fr auto; align-items: center; gap: 2px 12px; }
  .pending-summary__head { padding-inline-end: 0; }
  .pending-summary__groups { padding-inline-end: 42px; }
  .pending-summary__foot { grid-column: 1 / -1; }
}
@container assistant-chat (max-width: 450px) {
  .pending-summary { gap: 5px; }
  .pending-summary__foot { gap: 2px 6px; }
  .frame--pending { padding-block: 10px 6px; }
}
.reply-copy { margin-block: -3px; }
.frame.refusal {
  flex-wrap: wrap;
  padding: var(--aeg-space-s2) var(--aeg-space-s3);
  border: 1px solid var(--aeg-tag-red-line);
  border-radius: var(--aeg-radius-md);
  background: color-mix(in srgb, var(--assistant-card-base) 82%, var(--aeg-tag-red-bg));
}
.frame.refusal .body {
  font-weight: var(--aeg-weight-semibold);
  color: var(--aeg-color-text);
}
.frame.refusal .kind {
  color: var(--aeg-tag-red-text);
  background: var(--aeg-tag-red-bg);
  border-color: var(--aeg-tag-red-line);
}
.typing {
  display: inline-flex;
  align-self: flex-start;
  align-items: center;
  gap: var(--aeg-space-s2);
  padding: var(--aeg-space-s1) var(--aeg-space-s3);
  border: 1px solid var(--aeg-color-border);
  border-radius: var(--aeg-radius-pill);
  background: var(--aeg-color-sunken);
  color: var(--aeg-color-text-secondary);
  font-size: var(--aeg-font-sm);
}
.typing__dot {
  flex: 0 0 6px;
  height: 6px;
  background: var(--aeg-color-overview-accent);
  border-radius: 50%;
}
.jump-latest {
  display: inline-flex;
  flex: none;
  align-items: center;
  justify-content: center;
  gap: 5px;
  margin-inline-start: auto;
  min-height: 32px;
  padding: 0 var(--aeg-space-s3);
  border: 1px solid var(--aeg-color-brand-line);
  border-radius: var(--aeg-radius-pill);
  background: var(--aeg-color-sunken);
  color: var(--assistant-accent);
  font: inherit;
  font-size: var(--aeg-font-xs);
  cursor: pointer;
}
.jump-latest:hover { background: var(--aeg-color-brand-soft); }
.proposal {
  border: 1px solid color-mix(in srgb, var(--aeg-tag-orange-line) 62%, var(--aeg-color-border));
  border-inline-start: 3px solid var(--aeg-tag-orange-text);
  background: linear-gradient(145deg, color-mix(in srgb, var(--assistant-reply) 87%, var(--aeg-tag-orange-bg)), var(--assistant-card-base));
  border-radius: var(--aeg-radius-lg);
  padding: var(--aeg-space-s3) var(--aeg-space-s4);
  display: flex;
  flex-direction: column;
  gap: var(--aeg-space-s2);
}
.proposal[data-state='cancelled'], .proposal[data-state='result'] {
  border-color: var(--assistant-edge);
  background: var(--assistant-card-fill);
}
.proposal__actions :deep(.ant-btn) {
  min-height: 36px;
  border-radius: var(--aeg-radius-md);
  padding-inline: var(--aeg-space-s3);
}
.proposal__head {
  display: flex;
  align-items: baseline;
  gap: var(--aeg-space-s2);
  flex-wrap: wrap;
  font-size: var(--aeg-font-sm);
}
.proposal__badge {
  flex: none;
  font-size: var(--aeg-font-xs);
  font-weight: var(--aeg-weight-semibold);
  line-height: 22px;
  color: var(--aeg-tag-orange-text);
  background: var(--aeg-color-card);
  border: 1px solid var(--aeg-tag-orange-line);
  border-radius: var(--aeg-radius-pill);
  padding: 0 var(--aeg-space-s2);
}
.proposal__text {
  word-break: break-word;
}
.proposal__summary {
  color: var(--aeg-color-text);
  overflow-wrap: anywhere;
  font-size: 15px;
  line-height: 1.5;
}
.proposal__targets, .proposal__impact, .proposal__warnings {
  display: flex;
  flex-wrap: wrap;
  gap: var(--aeg-space-s2);
  list-style: none;
  margin: 0;
  padding: 0;
  font-size: var(--aeg-font-xs);
}
.proposal__targets li {
  padding: 2px var(--aeg-space-s2);
  border: 1px solid var(--aeg-color-border);
  border-radius: var(--aeg-radius-pill);
  background: var(--aeg-color-sunken);
  overflow-wrap: anywhere;
}
.proposal__impact { color: var(--aeg-color-text-secondary); }
.proposal__warnings { color: var(--aeg-tag-orange-text); }
.proposal__badge[data-state='cancelled'] {
  color: var(--aeg-color-text-secondary);
  border-color: var(--aeg-color-border);
}
.proposal__badge[data-state='result'] {
  color: var(--aeg-color-text);
  background: var(--assistant-card-base);
  border-color: var(--assistant-edge);
}
.proposal__badge[data-status='已执行'] {
  color: var(--aeg-tag-green-text);
  background: var(--aeg-tag-green-bg);
  border-color: var(--aeg-tag-green-line);
}
.proposal__badge:is([data-status='执行失败'], [data-status='已拒绝']) {
  color: var(--aeg-tag-red-text);
  background: var(--aeg-tag-red-bg);
  border-color: var(--aeg-tag-red-line);
}
.proposal__details p {
  margin: 0 0 var(--aeg-space-s1);
  overflow-wrap: anywhere;
  color: var(--aeg-color-text-secondary);
  font-size: var(--aeg-font-xs);
}
.proposal__details pre {
  max-height: 180px;
  overflow: auto;
  margin: 0;
  padding: var(--aeg-space-s2);
  border-radius: var(--aeg-radius-sm);
  background: var(--aeg-color-sunken);
  white-space: pre-wrap;
  overflow-wrap: anywhere;
}
.decision {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  gap: 4px 16px;
  font-size: var(--aeg-font-sm);
  color: var(--aeg-color-text-secondary);
  word-break: break-word;
}
.decision button {
  min-height: 36px;
  border: 0;
  padding: 0;
  cursor: pointer;
  color: var(--aeg-color-overview-accent);
  font: inherit;
  overflow-wrap: anywhere;
  text-align: left;
  background: transparent;
}
.decision button:hover { text-decoration: underline; }
.linked-object {
  flex: none;
  display: flex;
  align-items: center;
  gap: 4px;
  border-bottom: 1px solid var(--assistant-edge);
  background: linear-gradient(105deg, color-mix(in srgb, var(--assistant-accent) 14%, transparent), transparent);
  padding: 2px var(--aeg-space-s2) 2px var(--aeg-space-s3);
}
.linked-object__ask {
  flex: 1;
  min-width: 0;
  display: flex;
  justify-content: space-between;
  align-items: center;
  gap: 8px;
  min-height: 46px;
  font: inherit;
  font-size: 13px;
  color: var(--aeg-color-text);
  background: transparent;
  border: 0;
  padding: 0;
  cursor: pointer;
}
.linked-object__title { display: flex; align-items: center; flex-wrap: wrap; gap: 0 8px; min-width: 0; }
.linked-object__title > span { color: var(--assistant-copy); font-size: 12px; overflow-wrap: anywhere; text-align: start; }
.linked-object__action { flex: none; font-weight: 600; color: var(--assistant-accent); }
.linked-object__ask:hover .linked-object__action { text-decoration: underline; }
.error > span { flex: 1; min-width: 0; }
.error .composer__tool { flex: none; }
.error .retry { font-weight: 600; color: inherit; text-decoration: underline; text-underline-offset: 3px; }
.error {
  display: flex;
  align-items: center;
  justify-content: space-between;
  padding-inline: var(--aeg-space-s2);
  margin: 0 0 var(--aeg-space-s2);
  border-radius: var(--aeg-radius-md);
  background: var(--aeg-tag-red-bg);
  color: var(--aeg-tag-red-text);
  font-size: var(--aeg-font-base);
  overflow-wrap: anywhere;
}
.composer {
  flex: none;
  align-self: center;
  width: min(calc(100% - 2 * var(--assistant-gutter)), var(--assistant-max));
  max-height: 76%;
  overflow-y: auto;
  overscroll-behavior: contain;
  padding: var(--aeg-space-s1) 2px var(--aeg-space-s2);
  scrollbar-width: thin;
}
.composer__session {
  display: flex;
  align-items: center;
  flex-wrap: wrap;
  gap: var(--aeg-space-s1) var(--aeg-space-s3);
  color: var(--assistant-copy);
  font-size: var(--aeg-font-sm);
  overflow-wrap: anywhere;
  margin-bottom: var(--aeg-space-s2);
}
.composer__session button { color: var(--assistant-accent); }
.composer__hint {
  margin: 0 0 var(--aeg-space-s2);
  color: var(--aeg-tag-orange-text);
  font-size: var(--aeg-font-base);
  overflow-wrap: anywhere;
}
.composer__context {
  display: grid;
  grid-template-columns: repeat(2, minmax(0, 1fr));
  gap: var(--aeg-space-s2);
  align-items: end;
  margin-bottom: var(--aeg-space-s2);
}
.composer__field {
  display: grid;
  gap: var(--aeg-space-s1);
  min-width: 0;
}
.composer__field label {
  color: var(--aeg-color-text-secondary);
  font-size: var(--aeg-font-sm);
}
.composer__context :deep(.ant-input) {
  min-height: 36px;
  font-size: var(--aeg-font-md);
  border-color: var(--assistant-field-edge);
  border-radius: var(--aeg-radius-md);
  background: var(--assistant-field);
  box-shadow: none;
}
.composer__context :deep(.ant-input[aria-invalid='true']) {
  border-color: var(--aeg-color-status-danger);
}
.composer__box {
  display: flex;
  flex-direction: column;
  gap: var(--aeg-space-s2);
  padding: var(--aeg-space-s3);
  border: 1px solid var(--assistant-field-edge);
  border-radius: var(--aeg-radius-lg);
  background: var(--assistant-field);
  transition: border-color var(--aeg-motion-base), box-shadow var(--aeg-motion-base);
}
.composer__box:focus-within {
  border-color: var(--assistant-accent);
  box-shadow: 0 0 0 2px color-mix(in srgb, var(--assistant-accent) 24%, transparent);
}
.composer__box :deep(.ant-input) {
  min-height: 24px;
  padding: 0 var(--aeg-space-s1);
  border: none;
  box-shadow: none;
  background: transparent;
  resize: none;
  color: var(--aeg-color-text);
  font-size: var(--aeg-font-md);
  line-height: var(--aeg-lh-normal);
}
.composer :deep(.ant-input::placeholder) { color: var(--assistant-copy); }
.composer__actions { flex: none; }
.composer__actions :deep(.ant-btn) {
  min-height: 40px;
  border-radius: var(--aeg-radius-md);
}
.composer__meta .composer__actions :deep(.ant-btn-primary:not(:disabled)) {
  background: var(--aeg-color-masthead-tab);
  border-color: var(--aeg-color-masthead-tab);
  color: var(--aeg-color-masthead-tab-ink);
  font-weight: var(--aeg-weight-semibold);
}
.composer__meta .composer__actions :deep(.ant-btn-primary.is-empty) {
  border-color: var(--assistant-field-edge);
  color: var(--assistant-copy);
  background: var(--assistant-surface);
  box-shadow: none;
}
.composer__meta .composer__actions :deep(.ant-btn-primary.is-empty:not(:disabled):hover) {
  background: var(--assistant-surface);
  color: var(--aeg-color-text);
}
.composer__meta .composer__actions :deep(.ant-btn-primary:not(.is-empty):not(:disabled):hover) {
  filter: brightness(1.08);
  color: var(--aeg-color-masthead-tab-ink);
}
.composer__meta,
.composer__foot {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: var(--aeg-space-s2);
}
.composer__foot {
  gap: var(--aeg-space-s1);
  padding-top: var(--aeg-space-s1);
}
.composer__tools,
.composer__suggestion {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  gap: 2px var(--aeg-space-s2);
  min-width: 0;
}
.composer__suggestion {
  padding: var(--aeg-space-s1) var(--aeg-space-s2);
  margin-bottom: var(--aeg-space-s2);
  border-radius: var(--aeg-radius-md);
  background: var(--aeg-color-brand-soft);
  color: var(--aeg-color-text);
  font-size: var(--aeg-font-base);
}
.composer__suggestion strong { color: var(--aeg-tag-orange-text); }
.composer__tool {
  display: inline-flex;
  align-items: center;
  justify-content: center;
  gap: var(--aeg-space-s1);
  min-height: 32px;
  padding: var(--aeg-space-s1) var(--aeg-space-s2);
  border: 0;
  border-radius: var(--aeg-radius-md);
  background: transparent;
  color: var(--assistant-copy);
  font-size: var(--aeg-font-sm);
  cursor: pointer;
  white-space: nowrap;
}
.composer__tools .composer__tool {
  font-size: var(--aeg-font-base);
  min-height: 36px;
}
.composer__tool .anticon { font-size: var(--aeg-font-base); }
.composer__tool:is(:hover, [aria-expanded='true']):not(:disabled) {
  color: var(--aeg-color-text);
  background: var(--aeg-color-brand-soft);
}
.composer__tool:disabled { opacity: .65; cursor: default; }
.composer__region,
.composer__seat > span:last-child {
  max-width: 16ch;
  overflow: hidden;
  text-overflow: ellipsis;
  font-variant-numeric: tabular-nums;
}
.composer__region { max-width: 8ch; }
.composer__seat {
  min-width: 0;
  color: var(--assistant-accent);
}
.composer__count {
  margin-left: auto;
  display: flex;
  align-items: center;
  gap: var(--aeg-space-s4);
  color: var(--assistant-copy);
  font-variant-numeric: tabular-nums;
  font-size: var(--aeg-font-sm);
  white-space: nowrap;
}
.report-follow { display: flex; flex-wrap: wrap; gap: 8px; }
.report-follow:empty { display: none; }
.report-follow button {
  display: inline-flex; justify-content: center; align-items: center; gap: 6px;
  padding: 0 12px; min-height: 40px; border-radius: 10px;
  color: var(--aeg-color-overview-accent); background: var(--aeg-color-brand-soft);
  border: 1px solid var(--aeg-color-brand-line); font: inherit; cursor: pointer;
}
.report-follow button:hover { border-color: currentColor; }
:global(.assistant-report-dialog .ant-modal-content) {
  display: flex;
  flex-direction: column;
  max-height: calc(100dvh - 48px);
  border: 1px solid var(--aeg-color-border-strong);
  border-radius: var(--aeg-radius-xl);
  background: var(--aeg-color-elevated);
  box-shadow: var(--aeg-shadow-lg);
}
:global(.assistant-report-dialog .ant-modal-body) {
  overflow-y: auto;
  overscroll-behavior: contain;
  min-height: 0;
  scrollbar-width: thin;
  margin-inline: -4px;
  padding-inline: 4px;
  padding-bottom: 4px;
}
:global(.assistant-report-dialog .ant-modal-header) {
  padding-block-end: var(--aeg-space-s3);
  border-bottom: 1px solid var(--aeg-color-border);
  background: transparent;
}
:global(.assistant-report-dialog .ant-modal-title) { font-size: 18px; }
:global(.assistant-report-dialog :is(.ant-input, .ant-input-number)) {
  border-color: var(--aeg-color-border-strong);
  background: var(--aeg-color-card);
}
:global(.assistant-report-dialog :is(.ant-input, .ant-input-number-input)::placeholder) {
  color: var(--aeg-color-text-secondary);
  opacity: 1;
}

@media (max-height: 750px) {
  .chat__scroll { padding-block: var(--aeg-space-s3); }
  .welcome { gap: var(--aeg-space-s3); }
  .quick-task { min-height: 66px; padding-block: var(--aeg-space-s2); }
  .composer__box { gap: var(--aeg-space-s1); padding-block: var(--aeg-space-s2); }
}
/* 左栏高度受导航换行、侧栏和软键盘影响，以实际对话区的空间调整首屏。 */
@container assistant-timeline (max-height: 445px) {
  .welcome:not(.welcome--catalog) { gap: 12px; }
  .welcome__intro { padding-block: 0; }
  .welcome__intro p { margin-block-start: 4px; }
  .welcome__grid { gap: 8px; }
  .quick-task { min-height: 65px; padding-block: 8px; }
  .welcome__head { margin-block-end: 4px; }
}
@container assistant-chat (min-width: 701px) {
  .welcome__intro {
    padding: 20px 24px;
    border: 1px solid var(--assistant-edge);
    border-radius: 20px;
    background:
      radial-gradient(ellipse at 82% 88%, color-mix(in srgb, var(--assistant-accent) 14%, transparent), transparent 48%),
      linear-gradient(110deg, color-mix(in srgb, var(--assistant-accent) 9%, var(--assistant-surface)), var(--assistant-surface));
    box-shadow: inset 0 1px var(--aeg-color-glass-border);
  }
  .welcome__intro::after {
    inset: 0 0 0 40%;
    opacity: 1;
    border-radius: inherit;
    background-size: 112% auto;
  }
  .welcome__grid--grouped { grid-template-columns: repeat(4, minmax(0, 1fr)); }
  .welcome__grid--grouped .quick-task:nth-child(-n+2) {
    grid-column: span 2;
    min-height: 86px;
    background: linear-gradient(118deg, color-mix(in srgb, var(--task-accent) 14%, var(--assistant-card-base)), var(--assistant-card-base) 83%);
  }
  .welcome__grid--grouped .quick-task:nth-child(n+3) {
    min-height: 68px;
    gap: 10px;
    padding: 8px 12px;
    background: linear-gradient(110deg, color-mix(in srgb, var(--task-accent) 6%, var(--assistant-surface)), var(--assistant-surface));
    border-color: var(--assistant-edge);
  }
  .welcome__grid--grouped .quick-task:nth-child(n+3):hover { border-color: var(--task-accent); }
  .welcome__grid--grouped .quick-task:nth-child(n+3) .quick-task__copy strong { font-size: 15px; }
  .welcome__grid--grouped .quick-task:nth-child(n+3) :is(.quick-task__detail, .quick-task__arrow) { display: none; }
}
@container assistant-timeline (max-height: 405px) {
  .welcome__sync { display: none; }
  .welcome__intro { padding-block: 4px; }
}
@container assistant-chat (max-width: 700px) {
  .welcome__sync { display: none; }
  .composer__keys, .welcome__intro::after { display: none; }
  .quick-task { padding: var(--aeg-space-s3); }
  .quick-task__arrow { display: none; }
}
@container assistant-chat (max-width: 550px) {
  .jump-latest { width: 32px; padding: 0; }
  .jump-latest > span:last-child { display: none; }
  .turn__assistant:has(.result__evidence) .frame--answer .body { text-wrap: balance; word-break: keep-all; }
  .welcome { gap: var(--aeg-space-s3); }
  .welcome__grid { gap: var(--aeg-space-s2); }
  .welcome__intro { padding: 2px 0; }
  .welcome__intro p { margin-block-start: var(--aeg-space-s1); }
  .quick-task { gap: var(--aeg-space-s2); }
  .quick-task__icon { font-size: var(--aeg-font-md); width: 28px; height: 28px; border-radius: 8px; }
  .quick-task__copy strong { font-size: var(--aeg-font-base); }
  .quick-task__detail { display: none; }
  .quick-task { min-height: 54px; padding: 8px; }
  .dockbar__chevron { display: none; }
  .dockbar__button { justify-content: center; }
  .turn__assistant { max-width: 100%; }
  .composer__box { padding: var(--aeg-space-s3) var(--aeg-space-s2) var(--aeg-space-s2); }
  .composer__tool { padding-inline: var(--aeg-space-s1); min-height: 36px; }
  .composer__tools { gap: var(--aeg-space-s1); }
  .composer__tools .composer__tool { font-size: var(--aeg-font-sm); }
  .composer__region { max-width: 6ch; }
  .composer__actions :deep(.ant-btn) { padding-inline: var(--aeg-space-s2); }
  .composer__foot { gap: 0; }
  .composer__info { min-width: 32px; }
  .composer__count { margin-right: var(--aeg-space-s1); }
  .frame--answer { padding-left: var(--aeg-space-s3); gap: var(--aeg-space-s1); }
}
@container assistant-chat (max-width: 410px) {
  .composer__tools .composer__tool :deep(.anticon) { display: none; }
  .composer__tools .composer__tool { padding-inline: var(--aeg-space-s1); }
  .composer__region { display: none; }
  .composer__meta { gap: 0; }
  .recent-alert__title strong { font-size: 13px; }
}
@container assistant-chat (max-width: 340px) {
  .composer__seat-prefix { display: none; }
  .jump-latest { margin-inline: 2px; }
  .quick-task { padding: var(--aeg-space-s2); min-height: 50px; }
  .composer__tools { gap: 0; }
  .composer__seat > span:last-child { max-width: 11ch; }
  .composer__actions :deep(.ant-btn) { padding-inline: var(--aeg-space-s2); }
}
@container assistant-chat (max-width: 300px) {
  .quick-task { gap: 5px; }
  .quick-task__icon { width: 20px; height: 24px; background: none; }
  .composer__actions :deep(.ant-btn-primary .anticon) { display: none; }
  .composer__actions :deep(.ant-btn-primary span) { margin-inline: 0; }
  .composer__tools .composer__tool { padding-inline: 3px; }
}
@container assistant-timeline (max-height: 368px) and (max-width: 550px) {
  .welcome:not(.welcome--catalog) { gap: 6px; }
  .welcome__intro p:not([role="status"]) { display: none; }
  .recent-alert { padding: 8px 10px; gap: 3px; }
  .recent-alert__title strong { overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }
  .welcome__grid { gap: 6px; }
  .quick-task { min-height: 44px; padding-block: 6px; }
  .welcome__intro h2 { font-size: 19px; }
}
@media (max-height: 700px) {
  .panel--compact .chat__scroll { padding-block: 6px; }
}
@container assistant-timeline (max-height: 294px) {
  .welcome:not(.welcome--catalog) { gap: 2px; }
  .welcome__intro { padding-block: 0; }
  .welcome__sources { margin-top: 0; font-size: 13px; }
  .welcome__sources button, .welcome__disclosure { min-height: 30px; }
  .welcome__grid { gap: 4px 6px; }
  .recent-alert { display: none; }
  .welcome__intro p:not([role="status"]) { display: none; }
  .welcome__head { margin: 0; }
}
@media (prefers-reduced-motion: reduce) {
  .dockpane-enter-active,
  .dockpane-leave-active { animation: none; }
}
</style>

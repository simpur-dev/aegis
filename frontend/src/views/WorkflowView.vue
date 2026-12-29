<script setup lang="ts">
/**
 * 工作流编排页（沉浸式）：56px 编辑器头部 + 全屏 Vue Flow 画布 + 400px 覆盖式右栏。
 *
 * 结构对齐 Dify 工作流编辑器：应用侧栏/顶栏/页脚在 `/workflow` 路由上全部让位，
 * 画布不再被左右两列挤压；面板从头部下沿盖住画布右侧，关闭后画布恢复满宽。
 * 四个 store 仍由本页注入，画布事件粘合在 useWorkflowCanvas。
 */
import '@vue-flow/core/dist/style.css'
import '@vue-flow/core/dist/theme-default.css'
import '@vue-flow/minimap/dist/style.css'
import '@vue-flow/controls/dist/style.css'

import { VueFlow, MarkerType, type EdgeMouseEvent, type NodeMouseEvent } from '@vue-flow/core'
import { Background } from '@vue-flow/background'
import { Controls } from '@vue-flow/controls'
import { MiniMap } from '@vue-flow/minimap'
import { useMediaQuery } from '@vueuse/core'
import { message, Modal, Button as AButton } from 'ant-design-vue'
import { computed, onMounted, onUnmounted, ref, watch } from 'vue'
import { onBeforeRouteLeave, useRoute, useRouter } from 'vue-router'

import { formatOperatingTime } from '@/utils/clock'
import HazardResearch from '@/components/research/HazardResearch.vue'
import DefinitionInspector from '@/components/workflow/DefinitionInspector.vue'
import NodeInspector from '@/components/workflow/NodeInspector.vue'
import RuntimePanel from '@/components/workflow/RuntimePanel.vue'
import BlockSelector from '@/components/workflow/editor/BlockSelector.vue'
import CanvasContextMenu from '@/components/workflow/editor/CanvasContextMenu.vue'
import EditorHeader from '@/components/workflow/editor/EditorHeader.vue'
import EditorToolbar from '@/components/workflow/editor/EditorToolbar.vue'
import NodeLocator from '@/components/workflow/editor/NodeLocator.vue'
import NodePanel from '@/components/workflow/editor/NodePanel.vue'
import { type ContextMenuItem, type LocatorNode } from '@/components/workflow/editor/menus'
import ShortcutHelp from '@/components/workflow/editor/ShortcutHelp.vue'
import { beforeDraftChange, confirmDiscardUnsaved, installUnsavedGuard } from '@/components/workflow/confirmDiscard'
import { provideEditorContext } from '@/components/workflow/editor/context'
import { provideBlockInsertion, type InsertionRequest } from '@/components/workflow/editor/insertion'
import { createNodeDef } from '@/components/workflow/registry'
import { WORKFLOW_EDGE_TYPES, WORKFLOW_NODE_TYPES } from '@/components/workflow/nodeComponents'
import { overlayFlowBoxes, useWorkflowCanvas, visibleFlowBox } from '@/components/workflow/useWorkflowCanvas'
import { useWorkflowShortcuts } from '@/components/workflow/useWorkflowShortcuts'
import {
  desiredWorkflowQuery,
  nextWorkflowQuery,
  readWorkflowDeepLink,
  type WorkflowUrlState,
} from '@/composables/workflow/urlState'
import {
  CANVAS_DEFAULT_ZOOM,
  NODE_FOOTPRINT,
  freeDropPosition,
  nextNodeId,
  type NodeType,
  type Position,
} from '@/utils/graph'

const context = provideEditorContext()
const { catalog, document: documentStore, editor, run } = context
const route = useRoute()
const router = useRouter()
const RESEARCH_MODE_STORAGE_KEY = 'aegis.workflow.research'
// 工单/画布链接优先于上次的模式偏好。只有研究入口才读取研究参数。
const editorLink = computed(() => {
  const link = readWorkflowDeepLink(route.query)
  return !!(link.instance || link.workflow || link.lineage)
})
const researchMode = ref(!editorLink.value && (route.query.mode === 'research' || readResearchMode()))
const researchEntry = computed(() => {
  if (route.query.mode !== 'research' || editorLink.value) return {}
  const { run, region_code, hazard, from } = route.query
  if (typeof run === 'string' && /^run_[a-f0-9]{16}$/.test(run)) return { run }
  if (typeof region_code === 'string' && /^[0-9]{6}$/.test(region_code)) {
    return {
      regionCode: region_code,
      hazard: typeof hazard === 'string' ? hazard : '',
      origin: from === 'drill' ? '演练' : '上报',
    }
  }
  return {}
})
watch([editorLink, () => route.query.mode], ([hasEditorLink, mode]) => {
  if (hasEditorLink) researchMode.value = false
  else if (mode === 'research') researchMode.value = true
})

async function resetResearchEntry(): Promise<void> {
  if (route.query.mode !== 'research') return
  const query = { ...route.query }
  for (const key of ['run', 'region_code', 'hazard', 'from']) delete query[key]
  if (!researchMode.value) delete query.mode
  await router.replace({ query })
}

function readResearchMode(): boolean {
  try {
    return localStorage.getItem(RESEARCH_MODE_STORAGE_KEY) === 'true'
  } catch {
    return false
  }
}

async function setResearchMode(value: boolean): Promise<void> {
  researchMode.value = value
  if (value && editorLink.value) {
    const query = { ...route.query, mode: 'research' } as typeof route.query
    for (const key of ['instance', 'workflow', 'lineage']) delete query[key]
    void router.replace({ query })
  } else if (!value) {
    await resetResearchEntry()
    if (urlReady) syncUrl()
  }
  try {
    localStorage.setItem(RESEARCH_MODE_STORAGE_KEY, String(value))
  } catch {
    // Storage can be disabled in private browsing.
  }
}

let discardOnLeave = false
onBeforeRouteLeave(() => {
  discardOnLeave = false
  if (!documentStore.hasUnsavedChanges) return true
  return new Promise<boolean>((resolve) => {
    beforeDraftChange(documentStore, '离开流程编排', discarded => {
      discardOnLeave = discarded
      resolve(true)
    }, () => resolve(false))
  })
})

const lastDraft = computed(() =>
  !editorLink.value && !documentStore.isDirty && !documentStore.lineageId && view.value.nodes.length === 0
    ? documentStore.recentDrafts[0] : undefined,
)

async function resumeFromResearch(): Promise<void> {
  const id = lastDraft.value?.id
  if (!id || documentStore.loading) return
  await setResearchMode(false)
  if (!researchMode.value && lastDraft.value?.id === id) resumeDraft(id)
}

function resumeDraft(id: string): void {
  if (documentStore.loading) return
  beforeDraftChange(documentStore, '打开草稿', async () => {
    if (!await documentStore.openLineage(id)) return
    run.leaveInstance({ kind: 'draft' })
    closePanel()
  })
}

const canvasRef = ref<HTMLElement | null>(null)
const compactEditor = useMediaQuery('(max-width: 720px)')

const {
  view,
  selection,
  marqueeBox,
  fitToGraph,
  strokeScale,
  onConnect,
  onNodeClick,
  onEdgeClick,
  onPaneClick,
  onCanvasMouseDown,
  onCanvasMouseMove,
  onNodeDragStart,
  onNodeDragStop,
  onDragOver,
  onDrop,
  screenPointToFlow,
  selectNode,
  deleteSelection,
  copySelection,
  cutSelection,
  pasteClipboard,
  duplicateSelection,
  undo,
  redo,
  moveSelection,
  resetZoom,
  zoomTo100,
  zoomTo50,
  zoomInStep,
  zoomOutStep,
  focusNodeById,
  keepNodeVisible,
} = useWorkflowCanvas(context, {
  canvasRef,
  notify: (text, tone) => {
    if (tone === 'error') message.error(text)
    else message.success(text)
  },
})
const request = ref<InsertionRequest | null>(null)
provideBlockInsertion({
  request,
  open: (next) => {
    if (documentStore.canEdit) request.value = next
  },
  close: () => {
    request.value = null
  },
})

const helpOpen = ref(false)
const locateOpen = ref(false)

type MenuKind = 'node' | 'selection' | 'edge' | 'pane'
interface MenuState {
  x: number
  y: number
  kind: MenuKind
  items: ContextMenuItem[]
  point?: Position
}

const menu = ref<MenuState | null>(null)

function nodeMenuItems(multiple: boolean): ContextMenuItem[] {
  const items: ContextMenuItem[] = []
  if (!multiple) items.push({ id: 'open', label: '打开配置' })
  items.push(
    { id: 'copy', label: '复制', shortcut: 'Mod+C' },
    { id: 'cut', label: '剪切', shortcut: 'Mod+X' },
    { id: 'duplicate', label: '创建副本', shortcut: 'Mod+D' },
    { id: 'delete', label: '删除', shortcut: 'Delete', danger: true, separator: false },
  )
  return items
}

function paneMenuItems(): ContextMenuItem[] {
  const writable = documentStore.canEdit
  return [
    { id: 'paste', label: '粘贴', shortcut: 'Mod+V', disabled: !writable },
    { id: 'add', label: '添加节点', disabled: !writable },
    { id: 'note', label: '添加备注', disabled: !writable },
    { id: 'sep-edit', label: '', separator: true },
    { id: 'undo', label: '撤销', shortcut: 'Mod+Z', disabled: !documentStore.canUndo },
    { id: 'redo', label: '重做', shortcut: 'Mod+Y', disabled: !documentStore.canRedo },
    { id: 'sep-view', label: '', separator: true },
    { id: 'organize', label: '自动整理', shortcut: 'Mod+O', disabled: !writable },
    { id: 'fit', label: '适配画布', shortcut: 'Mod+1' },
    { id: 'sep-help', label: '', separator: true },
    { id: 'help', label: '快捷键', shortcut: '?' },
  ]
}

function pointerCoords(event: MouseEvent | TouchEvent): { x: number; y: number } {
  if ('clientX' in event) return { x: event.clientX, y: event.clientY }
  const touch = event.touches[0] ?? event.changedTouches[0]
  return { x: touch?.clientX ?? 0, y: touch?.clientY ?? 0 }
}

function openNodeMenu({ event, node }: NodeMouseEvent): void {
  event.preventDefault()
  const { x, y } = pointerCoords(event)
  if (node.type === 'note') {
    selectNode(null)
    editor.selectNote(node.id)
    menu.value = {
      x,
      y,
      kind: 'node',
      items: [
        { id: 'delete-note', label: '删除备注', shortcut: 'Delete', danger: true, disabled: !documentStore.canEdit },
      ],
    }
    return
  }
  if (!selection.isNodeSelected(node.id)) selectNode(node.id)
  const multiple = selection.selectedNodeIds.value.length > 1
  menu.value = {
    x,
    y,
    kind: multiple ? 'selection' : 'node',
    items: nodeMenuItems(multiple).map((item) => ({
      ...item,
      disabled: !documentStore.canEdit && item.id !== 'open' && item.id !== 'copy',
    })),
  }
}

function openEdgeMenu({ event, edge }: EdgeMouseEvent): void {
  event.preventDefault()
  const { x, y } = pointerCoords(event)
  if (!selection.isEdgeSelected(edge.id)) selection.clickEdge(edge.id)
  menu.value = {
    x,
    y,
    kind: 'edge',
    items: [
      { id: 'delete-edge', label: '删除连线', shortcut: 'Delete', danger: true, disabled: !documentStore.canEdit },
    ],
  }
}

function openPaneMenu(event: MouseEvent): void {
  event.preventDefault()
  if (!selection.isEmpty.value) selection.clickBlank()
  menu.value = {
    x: event.clientX,
    y: event.clientY,
    kind: 'pane',
    items: paneMenuItems(),
    point: screenPointToFlow(event.clientX, event.clientY),
  }
}

function addNoteAt(point: Position): void {
  const noteId = documentStore.addNote({ x: Math.round(point.x), y: Math.round(point.y) })
  if (noteId !== null) editor.selectNote(noteId)
}

function onMenuSelect(id: string): void {
  const current = menu.value
  menu.value = null
  switch (id) {
    case 'open':
      revealPanel('node')
      return
    case 'copy':
      void copySelection()
      return
    case 'cut':
      void cutSelection()
      return
    case 'duplicate':
      duplicateSelection()
      return
    case 'delete':
      deleteSelection()
      return
    case 'delete-note': {
      const noteId = editor.selectedNoteId
      if (noteId !== null) {
        documentStore.removeNote(noteId)
        editor.selectNote(null)
      }
      return
    }
    case 'delete-edge':
      deleteSelection()
      return
    case 'paste':
      void pasteClipboard(current?.point)
      return
    case 'add':
      if (current !== null) request.value = { x: current.x, y: current.y, placement: 'cursor' }
      return
    case 'note':
      if (current?.point !== undefined) addNoteAt(current.point)
      return
    case 'undo':
      undo()
      return
    case 'redo':
      redo()
      return
    case 'organize':
      autoLayoutAndFit()
      return
    case 'fit':
      void fitToGraph()
      return
    case 'help':
      helpOpen.value = true
      return
    default:
      return
  }
}

const locatorNodes = computed<LocatorNode[]>(() =>
  (documentStore.document?.nodes ?? []).map((node) => ({ id: node.node_id, name: node.name, type: node.type })),
)

function pickLocatedNode(id: string): void {
  selectNode(id)
  if (compactEditor.value) closePanel()
  else revealPanel('node')
  void focusNodeById(id)
}

useWorkflowShortcuts(
  {
    save: saveDraft,
    deleteSelection,
    copy: copySelection,
    cut: cutSelection,
    paste: () => pasteClipboard(),
    duplicate: duplicateSelection,
    undo,
    redo,
    setMode: (mode) => editor.setCanvasMode(mode),
    organize: autoLayoutAndFit,
    zoomToFit: () => void fitToGraph(),
    resetZoom,
    zoomTo100,
    zoomTo50,
    zoomIn: zoomInStep,
    zoomOut: zoomOutStep,
    help: () => {
      helpOpen.value = true
    },
    locate: () => {
      locateOpen.value = true
    },
    moveSelection,
  },
  () => !researchMode.value,
)

type PanelTab = 'run' | 'def' | 'node'
const PANEL_STORAGE_KEY = 'aegis.workflow.panel'
const panelOpen = ref(false)
const panelTab = ref<PanelTab>(readPanelTab())

watch(
  panelOpen,
  () => {
    if (run.systemChain && window.matchMedia('(min-width: 721px)').matches) void fitToGraph()
  },
  { flush: 'post' },
)

watch(
  [panelOpen, panelTab, () => editor.selectedNodeId, compactEditor],
  ([open, tab, nodeId, compact], _, onCleanup) => {
    if (run.systemChain || researchMode.value) return
    if (!open || compact) {
      keepNodeVisible(null)
      return
    }
    if (tab !== 'node' || !nodeId) return
    const frame = requestAnimationFrame(() => keepNodeVisible(nodeId))
    onCleanup(() => cancelAnimationFrame(frame))
  },
  { flush: 'post' },
)

function readPanelTab(): PanelTab {
  try {
    const saved = localStorage.getItem(PANEL_STORAGE_KEY)
    if (saved === 'run' || saved === 'def' || saved === 'node') return saved
  } catch {
    /* 隐私模式或存储被禁：用默认档 */
  }
  return 'run'
}

function openPanel(tab: PanelTab): void {
  if (panelOpen.value && panelTab.value === tab) {
    panelOpen.value = false
    return
  }
  revealPanel(tab)
}

/**
 * 内容驱动的开档（选中节点、插入节点）：已经开着就只换档。
 * 走 openPanel 会把"再点一次就关"的手感带进来——连加两颗节点，第二颗刚选中就把面板关了。
 */
function revealPanel(tab: PanelTab): void {
  panelTab.value = tab
  panelOpen.value = true
  try {
    localStorage.setItem(PANEL_STORAGE_KEY, tab)
  } catch {
    /* 存不下就算了 */
  }
}

function closePanel(): void {
  panelOpen.value = false
}

function selectPanel(tab: PanelTab): void {
  panelTab.value = tab
  try {
    localStorage.setItem(PANEL_STORAGE_KEY, tab)
  } catch {
    /* 存不下就算了 */
  }
}

/**
 * 深链：`?lineage=` 打开草稿，`?workflow=` 打开只读版本，`?instance=` 直接落在一张工单上。
 *
 * 开页失败一律走页面横幅，不再弹 toast：toast 浮在同一个顶部居中位置，会把
 * 带"重试"的目录横幅整个盖住（真机实测：两句话叠成一团，按钮点不到）。
 */
const pendingPath = ref<string | null>(null)
const pendingOpen = computed(() =>
  pendingPath.value === route.fullPath && !documentStore.hasUnsavedChanges && documentStore.loadIssue?.unavailable
    ? documentStore.loadIssue : null,
)

async function openLinkedDocument(): Promise<void> {
  const path = route.fullPath
  const { lineage, workflow, instance } = readWorkflowDeepLink(route.query)
  pendingPath.value = null
  if (lineage) {
    if (await documentStore.openLineage(lineage)) editor.setMode({ kind: 'draft' })
  } else if (workflow) {
    if (await documentStore.openVersion(workflow)) editor.setMode({ kind: 'version', workflowId: workflow })
  }
  if (!instance && (lineage || workflow) && documentStore.loadIssue?.unavailable) pendingPath.value = path
}

async function bootstrap(): Promise<void> {
  const deepLink = readWorkflowDeepLink(route.query)

  const loads = Promise.all([
    catalog.loadNodeTypes(),
    catalog.syncDefinitionsQuietly('定义列表没加载'),
    run.syncInstancesQuietly(),
  ])
  await openLinkedDocument()
  if (deepLink.instance !== '') await run.focusInstance(deepLink.instance)
  await loads

  urlReady = true
  syncUrl()
}

function currentUrlState(): WorkflowUrlState {
  return {
    lineageId: documentStore.lineageId,
    publishedWorkflowId: documentStore.publishedWorkflowId,
    mode: editor.mode,
    instance:
      run.instance === null ? null : { instanceId: run.instance.instance_id, workflowId: run.instance.workflow_id },
  }
}

let urlReady = false

function syncUrl(): void {
  if (route.name !== 'workflow' || researchMode.value || pendingOpen.value) return
  const next = nextWorkflowQuery(route.query, desiredWorkflowQuery(currentUrlState()))
  if (!next.changed) return
  void router.replace({ query: next.query })
}

// 打开、发布、切换实例都会改这几样；地址栏跟着走，F5 才能回到同一张画布。
watch(
  () =>
    [documentStore.lineageId, documentStore.publishedWorkflowId, editor.mode, run.instance?.instance_id ?? ''] as const,
  () => {
    if (urlReady) syncUrl()
  },
  { deep: true },
)

async function saveDraft(): Promise<void> {
  if (!documentStore.canEdit || !documentStore.isDirty) return
  if (await documentStore.flush()) {
    if (!documentStore.isDirty) message.success('草稿已保存')
  } else if (!saveUnavailable.value) {
    message.error(documentStore.error ?? documentStore.validationErrors[0] ?? '当前草稿无法保存，请检查流程名称')
  }
}

async function publish(): Promise<void> {
  if (await documentStore.publish()) {
    const version = documentStore.publishedVersion
    message.success(version === null ? '版本已发布' : `已发布 v${version}`)
    return
  }
  if (documentStore.error !== null) message.error(documentStore.error)
}

function createDraft(): void {
  if (documentStore.loading) return
  const proceed = (): void => {
    documentStore.resetDocument()
    run.leaveInstance({ kind: 'draft' })
    selectNode(null)
    editor.selectNote(null)
    message.success('已新建空白画布')
  }
  // 有未保存改动时先确认：一按就清空、只弹一句 toast 的话，重画的成本全在值班员身上
  beforeDraftChange(documentStore, '新建画布', proceed)
}

function reloadServerDraft(): void {
  confirmDiscardUnsaved('以服务器草稿为准', async () => {
    if (await documentStore.reloadDraft()) run.leaveInstance({ kind: 'draft' })
  })
}

/** 覆盖会用本地内容冲掉别的会话刚存的草稿，草稿没有历史可退——先问一句。 */
function overwriteDraft(): void {
  Modal.confirm({
    title: '用本地内容覆盖服务器草稿？',
    content: '另一会话已保存过这一版；覆盖会把它那一版冲掉，且无法从草稿历史撤回。',
    okText: '覆盖服务器',
    cancelText: '取消',
    onOk: () => void documentStore.overwriteDraft(),
  })
}

/** 重排之后把整条链路收进视野——不然重排完节点跑到视口外，看上去像链路被删了。 */
function autoLayoutAndFit(): void {
  if (!documentStore.canEdit) return
  documentStore.autoLayout()
  void fitToGraph()
}

let detachUnsavedGuard: (() => void) | null = null

/** 顶部胶囊只回答“存没存上”；完整句子（保存时刻、失败原因）在 title 里。 */
const saveIndicator = computed(() => {
  if (pendingOpen.value) return { tone: 'warn' as const, text: '未加载', title: '关联内容尚未加载，恢复连接后可重试' }
  if (documentStore.loading && !documentStore.lineageId)
    return { tone: 'idle' as const, text: '读取中…', title: '正在读取工作流' }
  const state = documentStore.saveState
  if (state.kind === 'clean' && !documentStore.lineageId)
    return { tone: 'idle' as const, text: '新草稿', title: '添加节点后将自动保存' }
  if (state.kind === 'clean') return { tone: 'ok' as const, text: '已保存', title: documentStore.statusText }
  if (state.kind === 'dirty') return { tone: 'warn' as const, text: '未保存', title: documentStore.statusText }
  if (state.kind === 'saving') return { tone: 'idle' as const, text: '保存中…', title: documentStore.statusText }
  if (state.kind === 'conflict')
    return { tone: 'bad' as const, text: '草稿冲突', title: '草稿已被其他会话修改，自动保存已暂停' }
  return { tone: 'bad' as const, text: '保存失败', title: documentStore.statusText }
})

const waitingTickets = computed(() => [...run.instances].reverse().filter((row) => row.status === 'waiting'))

const conflict = computed(() => (documentStore.saveState.kind === 'conflict' ? documentStore.saveState : null))

// 重连只补读失败的请求。保存失败由用户主动重试，不在联网事件里提交。
const retrying = ref(false)
const saveUnavailable = computed(() => {
  const state = documentStore.saveState
  return state.kind === 'error' && state.retryable && documentStore.isDirty
})
const reads = computed(() => [
  { label: route.query.lineage ? '关联草稿' : '关联版本', issue: pendingOpen.value, retry: openLinkedDocument },
  { label: '节点目录', issue: catalog.nodeTypesIssue, retry: () => catalog.retryNodeTypes() },
  { label: '定义列表', issue: catalog.definitionsIssue, retry: () => catalog.syncDefinitionsQuietly() },
  { label: '实例列表', issue: run.instancesIssue, retry: () => run.syncInstancesQuietly() },
].filter(row => row.issue))
const unavailable = computed(() => reads.value.filter(row => row.issue?.unavailable).map(row => row.label))
const recoveryText = computed(() => {
  const lines: string[] = []
  if (saveUnavailable.value) lines.push('草稿未保存，请保留当前页面。')
  if (unavailable.value.length) lines.push(`${unavailable.value.join('、')}暂时无法同步。`)
  for (const { issue } of reads.value) {
    if (issue && !issue.unavailable) lines.push(issue.message)
  }
  return lines.length ? lines : null
})
const surfaceErrors = computed(() => {
  const handled = saveUnavailable.value || pendingOpen.value || (conflict.value && !documentStore.loadIssue)
  const rows = [handled ? null : documentStore.error, editor.error, catalog.actionError]
  return [...new Set(rows.filter((row): row is string => !!row))]
})

function rename(next: string): void {
  documentStore.setMeta({ name: next })
}

async function retryWorkflow(manual: boolean): Promise<void> {
  if (retrying.value) return
  retrying.value = true
  try {
    const tasks = reads.value.filter(row => manual || row.issue?.unavailable).map(row => row.retry())
    if (manual && saveUnavailable.value) tasks.push(saveDraft())
    await Promise.all(tasks)
  } finally {
    retrying.value = false
  }
}

function retryReads(): void {
  if (unavailable.value.length) void retryWorkflow(false)
}

function handleNodeClick(event: NodeMouseEvent): void {
  onNodeClick(event)
  if (!compactEditor.value && event.node.type !== 'note' && !event.event.shiftKey) revealPanel('node')
}

/** 运行面板里点一行步骤：把画布带到那颗节点上，并打开它的参数面板。 */
async function focusRuntimeNode(nodeId: string): Promise<void> {
  selectNode(nodeId)
  await focusNodeById(nodeId)
  revealPanel('node')
}

/** 点实例行只带画布，不换右栏：值班员正在读的就是这条时间线，把它换成参数面板等于把人赶走。 */
async function locateCanvasNode(nodeId: string): Promise<void> {
  selectNode(nodeId)
  await focusNodeById(nodeId)
}

/** 空白处双击：打开块选择器，新节点落在光标处（Dify 画布的同一条动作）。 */
function onCanvasDoubleClick(event: MouseEvent): void {
  if (!documentStore.canEdit) return
  const target = event.target
  if (!(target instanceof HTMLElement)) return
  if (
    target.closest(
      '.vue-flow__node, .vue-flow__edge, .vue-flow__controls, .vue-flow__minimap, .vue-flow__panel, .ed-toolbar, .ed-panel, button, input, textarea, a',
    ) !== null
  )
    return
  request.value = { x: event.clientX, y: event.clientY, placement: 'cursor' }
}

function openAddAtCenter(event: MouseEvent): void {
  const rect = (event.currentTarget as HTMLElement).getBoundingClientRect()
  request.value = { x: rect.right, y: rect.bottom, placement: 'center' }
}

function openFirstBlock(): void {
  const rect = canvasRef.value?.getBoundingClientRect()
  if (rect === undefined) return
  request.value = { x: rect.left + rect.width / 2, y: rect.top + rect.height / 2, placement: 'center' }
}

/** 屏幕锚点 → 新节点左上角（flow 坐标）：光标居中，工具栏/空态落在可视区中心。 */
function placementOf(next: InsertionRequest): Position {
  const rect = canvasRef.value?.getBoundingClientRect()
  const screenX = next.placement === 'center' && rect !== undefined ? rect.left + rect.width / 2 : next.x
  const screenY = next.placement === 'center' && rect !== undefined ? rect.top + rect.height / 2 : next.y
  const point = screenPointToFlow(screenX, screenY)
  return { x: point.x - NODE_FOOTPRINT.width / 2, y: point.y - NODE_FOOTPRINT.height / 2 }
}

/** `visibleFlowBox` 收的是点对点投影，画布给的是 (x, y) 两参数，这里补一层适配。 */
function project(point: Position): Position {
  return screenPointToFlow(point.x, point.y)
}

function addNoteAtCenter(): void {
  const rect = canvasRef.value?.getBoundingClientRect()
  if (rect === undefined) return
  const point = screenPointToFlow(rect.left + rect.width / 2, rect.top + rect.height / 2)
  /* 备注垫在所有执行节点下面：落点若压着节点，便签会整张被盖住、连拖都拖不出来。 */
  const taken = view.value.nodes.map((item) => ({ x: item.position.x, y: item.position.y }))
  const at = freeDropPosition(
    taken,
    { x: point.x - 110, y: point.y - 70 },
    24,
    visibleFlowBox(canvasRef.value, project),
    overlayFlowBoxes(canvasRef.value, project),
  )
  const noteId = documentStore.addNote({ x: Math.round(at.x), y: Math.round(at.y) })
  if (noteId !== null) editor.selectNote(noteId)
}

function selectBlock(type: NodeType): void {
  const def = documentStore.definition
  const next = request.value
  request.value = null
  if (!documentStore.canEdit || def === null || next === null) return

  const node = createNodeDef(type, nextNodeId(def, type))
  if (next.edge !== undefined) {
    const source = view.value.nodes.find((item) => item.id === next.edge?.source)
    const target = view.value.nodes.find((item) => item.id === next.edge?.target)
    const at =
      source === undefined || target === undefined
        ? undefined
        : {
            x: Math.round((source.position.x + target.position.x) / 2),
            y: Math.round((source.position.y + target.position.y) / 2),
          }
    if (documentStore.insertNodeBetween(next.edge, node, at)) {
      selectNode(node.node_id)
      if (!compactEditor.value) revealPanel('node')
    } else {
      message.warning('原连线已变化，请重新选择插入位置')
    }
    return
  }

  const taken = view.value.nodes.map((item) => ({ x: item.position.x, y: item.position.y }))
  documentStore.addNode(
    node,
    freeDropPosition(
      taken,
      placementOf(next),
      24,
      visibleFlowBox(canvasRef.value, project),
      overlayFlowBoxes(canvasRef.value, project),
    ),
  )
  selectNode(node.node_id)
  if (!compactEditor.value) revealPanel('node')
}

onMounted(() => {
  void bootstrap()
  window.addEventListener('online', retryReads)
  // 库给的缩放/适配按钮只有图标没有名字：读屏与 axe 都读不出这是什么（真机扫到 critical）
  const controlNames: Record<string, string> = {
    'vue-flow__controls-zoomin': '放大',
    'vue-flow__controls-zoomout': '缩小',
    'vue-flow__controls-fitview': '适应画布',
    'vue-flow__controls-interactive': '锁定交互',
  }
  for (const [cls, label] of Object.entries(controlNames)) {
    const btn = document.querySelector(`.${cls}`)
    if (btn !== null) {
      btn.setAttribute('aria-label', label)
      btn.setAttribute('title', label)
    }
  }
  // 队列要自己长出新单子：值班员盯着这一页等工单时，页面不能一直是开页那一刻的快照
  run.startQueuePolling()
  // 「服务端已存定义」那一列同理：助手或同事刚存的那一版，不该靠刷新整页才看得见
  catalog.startDefinitionPolling()
  // 自动保存还在防抖里、或保存失败时，F5 仍会丢内容：守卫照旧装着
  detachUnsavedGuard = installUnsavedGuard(() => documentStore.hasUnsavedChanges)
})
onUnmounted(() => {
  window.removeEventListener('online', retryReads)
  run.stopPolling()
  run.stopQueuePolling()
  catalog.stopDefinitionPolling()
  if (discardOnLeave && documentStore.hasUnsavedChanges) documentStore.resetDocument()
  documentStore.dispose()
  detachUnsavedGuard?.()
  detachUnsavedGuard = null
})
</script>

<template>
  <div class="ed">
    <EditorHeader
      :name="documentStore.document?.name ?? '未命名防控链路'"
      :save-tone="saveIndicator.tone"
      :save-text="saveIndicator.text"
      :save-title="saveIndicator.title"
      :version="documentStore.publishedVersion"
      :waiting="waitingTickets.length"
      :polling="run.polling"
      :read-only="!documentStore.autoSaveEnabled"
      :can-publish="documentStore.canSave"
      :can-undo="documentStore.canUndo"
      :can-redo="documentStore.canRedo"
      :busy="documentStore.loading"
      @undo="undo"
      @redo="redo"
      @rename="rename"
      @save="saveDraft"
      @publish="publish"
      @refresh="run.refreshAll"
      @new-draft="createDraft"
      @layout="autoLayoutAndFit"
      @fit="fitToGraph"
      @open-panel="openPanel"
      :research-mode="researchMode"
      :recent-draft-name="lastDraft?.name"
      @resume-draft="resumeFromResearch"
      @toggle-research="setResearchMode"
    />

    <div class="ed-body" :class="{ 'has-panel': !researchMode && panelOpen }">
      <HazardResearch v-if="researchMode" :entry="researchEntry" @entry-consumed="resetResearchEntry" />
      <div
        v-if="!researchMode"
        ref="canvasRef"
        class="ed-canvas"
        :style="{ '--canvas-stroke-k': strokeScale }"
        data-testid="workflow-canvas"
        @drop="onDrop"
        @dragover="onDragOver"
        @dblclick="onCanvasDoubleClick"
        @mousedown="onCanvasMouseDown"
        @mousemove="onCanvasMouseMove"
      >
        <svg
          v-for="corner in ['top', 'bottom']"
          :key="corner"
          class="ed-circuit"
          :class="`ed-circuit--${corner}`"
          viewBox="0 0 320 160"
          aria-hidden="true"
        >
          <path
            d="M0 30H62L107 75H180 M0 49H48L92 93H205L226 114H273 M0 74H29L69 114H153 M0 98H23L65 140H174L190 156H304 M84 0L120 36H160L183 59H224"
          />
          <circle cx="180" cy="75" r="2" />
          <circle cx="273" cy="114" r="2" />
          <circle cx="153" cy="114" r="2" />
          <circle cx="304" cy="156" r="2" />
          <circle cx="224" cy="59" r="2" />
        </svg>
        <!-- 这里刻意不开 fit-view-on-init：它跑在"第一颗被测出尺寸的节点"上、且只跑一次，
             既会被手动拖入的第一颗节点吃掉（之后打开已存定义就不再 fit），又会按 maxZoom 把
             单颗节点放大到 2.0（真机量到可视区只剩 414×339 flow 单位，第二颗怎么放都出画布）。
             收拢视野改由 fitToGraph 显式做（见 useWorkflowCanvas），只在换定义时跑、且不许放大。 -->
        <VueFlow
          :nodes="view.nodes"
          :edges="view.edges"
          :node-types="WORKFLOW_NODE_TYPES"
          :edge-types="WORKFLOW_EDGE_TYPES"
          :edges-updatable="false"
          :delete-key-code="null"
          :selection-key-code="null"
          :elements-selectable="false"
          :zoom-on-double-click="false"
          :pan-on-drag="editor.canvasMode === 'hand' ? true : [1, 2]"
          :nodes-draggable="documentStore.canEdit && editor.canvasMode === 'pointer'"
          :nodes-connectable="documentStore.canEdit && editor.canvasMode === 'pointer'"
          :min-zoom="0.2"
          :max-zoom="2"
          :default-viewport="{ x: 40, y: 40, zoom: CANVAS_DEFAULT_ZOOM }"
          :default-edge-options="{ type: 'workflow', markerEnd: MarkerType.ArrowClosed }"
          @connect="onConnect"
          @node-click="handleNodeClick"
          @edge-click="onEdgeClick"
          @pane-click="onPaneClick"
          @node-drag-start="onNodeDragStart"
          @node-drag-stop="onNodeDragStop"
          @node-context-menu="openNodeMenu"
          @edge-context-menu="openEdgeMenu"
          @pane-context-menu="openPaneMenu"
        >
          <Background pattern-color="var(--aeg-color-editor-dot)" :gap="14" :size="1.5" />
          <!-- 空画布上不画小地图（里面什么都没有，只是块白框），但**得挂着**：
               落点让位要把它的真实尺寸当禁落区——第一颗节点贴着右下角落时它还没挂载，
               于是禁落区为空，节点落好后立刻被它盖住（真机量到 171×114px）。 -->
          <MiniMap
            :class="{ 'is-ghost': view.nodes.length === 0 }"
            node-color="var(--aeg-color-text-muted)"
            mask-color="color-mix(in srgb, var(--aeg-color-editor-canvas) 55%, transparent)"
          />
          <Controls />
        </VueFlow>

        <div
          v-if="marqueeBox !== null"
          class="ed-marquee"
          :style="{
            left: `${marqueeBox.left}px`,
            top: `${marqueeBox.top}px`,
            width: `${marqueeBox.width}px`,
            height: `${marqueeBox.height}px`,
          }"
        />

        <EditorToolbar
          class="ed-toolbar"
          :disabled="!documentStore.canEdit || documentStore.definition === null"
          :mode="editor.canvasMode"
          :show-inspect="compactEditor && editor.selectedNodeId !== null"
          @add="openAddAtCenter"
          @note="addNoteAtCenter"
          @layout="autoLayoutAndFit"
          @fit="fitToGraph"
          @mode="editor.setCanvasMode"
          @inspect="revealPanel('node')"
        />

        <div v-if="view.nodes.length === 0" class="ed-empty" data-testid="canvas-empty">
          <template v-if="lastDraft">
            <h2 class="ed-empty__title">继续上次的编排</h2>
            <button type="button" class="ed-resume" :disabled="documentStore.loading" data-testid="resume-draft"
              @click="resumeDraft(lastDraft.id)">
              <span class="ed-resume__name">{{ lastDraft.name }}</span>
              <small>{{ lastDraft.nodes }} 个节点 · {{ formatOperatingTime(lastDraft.updatedAt).slice(5,16) }} 保存</small>
              <span class="ed-resume__action">继续编辑 →</span>
            </button>
          </template>
          <template v-else>
            <h2 class="ed-empty__title">{{ pendingOpen ? '暂未打开此工作流' : '从第一步开始' }}</h2>
            <p class="ed-empty__desc">
              {{ pendingOpen ? '连接恢复后可重试。也可以新建画布。' : compactEditor ? '添加节点，或从工作流库中选择。' : '双击画布空白处，或选择下方操作。' }}
            </p>
          </template>
          <div class="ed-empty__actions">
            <button
              type="button"
              class="ed-empty__btn is-primary"
              :disabled="!documentStore.canEdit"
              @click="openFirstBlock"
            >
              添加第一个节点
            </button>
            <button type="button" class="ed-empty__btn" @click="openPanel('def')">工作流库</button>
          </div>
        </div>

        <!-- 浮层横幅共用一条栈：多条同时出现时上下排开，不互相盖住（重试按钮不能被盖）。 -->
        <div class="ed-banners" :class="{ 'has-recovery': recoveryText }">
          <p v-if="waitingTickets.length > 0" class="ed-banner is-todo" data-testid="waiting-banner">
            <span>有 {{ waitingTickets.length }} 张工单在等人签。</span>
            <a-button size="small" type="primary" @click="run.openFirstWaiting">打开第一张</a-button>
          </p>

          <!-- 冲突是两个会话同时写草稿时唯一正确的停手点：自动保存已暂停，等人选保留哪一版 -->
          <p v-if="conflict !== null" class="ed-banner is-bad" data-testid="draft-conflict">
            <span>
              草稿已被其他会话修改（服务器 r{{ conflict.serverRevision }} ／ 本地 r{{
                conflict.localRevision
              }}），自动保存已暂停。
            </span>
            <a-button size="small" :disabled="documentStore.loading" @click="reloadServerDraft">以服务器为准</a-button>
            <a-button size="small" danger :disabled="documentStore.loading" @click="overwriteDraft"
              >覆盖服务器</a-button
            >
          </p>

          <!-- 试运行结果画在草稿画布上：横幅必须说明它不是一次真实处置，否则按色块会被读成"跑过了" -->
          <p
            v-if="run.preview !== null && editor.mode.kind === 'draft'"
            class="ed-banner is-todo"
            data-testid="canvas-preview-banner"
          >
            <span>试运行结果（未写入任何持久面、无外部副作用），只存在 30 分钟。</span>
            <button type="button" class="ed-banner__retry" @click="run.clearPreview()">清除</button>
          </p>

          <p v-if="surfaceErrors.length > 0" class="ed-banner is-bad">{{ surfaceErrors.join('；') }}</p>
          <div v-if="recoveryText" class="ed-banner ed-recovery" :class="saveUnavailable ? 'is-bad' : 'is-warn'"
            data-testid="catalog-retry" role="status">
            <span>
              <strong>{{ unavailable.length ? '工作流连接异常' : saveUnavailable ? '草稿同步失败' : '工作流数据未更新' }}</strong>
              <span v-for="line in recoveryText" :key="line" class="ed-recovery__line">{{ line }}</span>
            </span>
            <button type="button" class="ed-banner__retry" :disabled="retrying || catalog.nodeTypesLoading"
              @click="retryWorkflow(true)">
              {{ retrying ? '重试中…' : saveUnavailable ? '重试保存' : '重试' }}
            </button>
          </div>
          <p v-else-if="catalog.hasDrift" class="ed-banner is-warn" data-testid="catalog-drift">
            节点目录与服务端不一致：{{ catalog.driftSummary }}
          </p>
          <p v-else-if="view.nodes.length > 0 && documentStore.validationErrors.length > 0" class="ed-banner is-warn">
            画布尚有 {{ documentStore.validationErrors.length }} 处待修正，详见「定义」面板的本地校验。
          </p>
        </div>
      </div>

      <NodePanel
        v-if="!researchMode && panelOpen"
        :panel="panelTab"
        :waiting="waitingTickets.length"
        :has-selection="editor.selectedNodeId !== null"
        :selected-node-id="editor.selectedNodeId"
        @close="closePanel"
        @select="selectPanel"
      >
        <NodeInspector v-if="panelTab === 'node'" :key="editor.selectedNodeId ?? undefined" />
        <DefinitionInspector v-else-if="panelTab === 'def'" @resume="resumeDraft" />
        <RuntimePanel v-else @focus-node="focusRuntimeNode" @locate-node="locateCanvasNode" />
      </NodePanel>

      <BlockSelector
        v-if="!researchMode && request !== null"
        :request="request"
        @select="selectBlock"
        @close="request = null"
      />
    </div>

    <CanvasContextMenu
      v-if="!researchMode && menu !== null"
      :x="menu.x"
      :y="menu.y"
      :items="menu.items"
      @select="onMenuSelect"
      @close="menu = null"
    />
    <ShortcutHelp v-if="!researchMode && helpOpen" @close="helpOpen = false" />
    <NodeLocator
      v-if="!researchMode && locateOpen"
      :nodes="locatorNodes"
      @close="locateOpen = false"
      @pick="pickLocatedNode"
    />
  </div>
</template>

<style scoped>
.ed {
  display: flex;
  flex-direction: column;
  height: 100%;
  background: transparent;
  color: var(--aeg-color-text);
}
.ed-body {
  position: relative;
  flex: 1;
  min-height: 0;
  overflow: hidden;
}
.ed-canvas {
  position: absolute;
  inset: 0;
  background-color: var(--aeg-color-editor-canvas);
}
html[data-theme='dark'] .ed-canvas {
  background-image:
    radial-gradient(
      ellipse at 62% 58%,
      color-mix(in srgb, var(--aeg-color-editor-bloom-violet) 26%, transparent),
      transparent 39%
    ),
    radial-gradient(
      ellipse at 45% 67%,
      color-mix(in srgb, var(--aeg-color-editor-bloom-blue) 46%, transparent),
      transparent 64%
    ),
    radial-gradient(
      ellipse at 24% 34%,
      color-mix(in srgb, var(--aeg-color-command-selected) 20%, transparent),
      transparent 49%
    );
}
.ed-circuit {
  display: none;
  position: absolute;
  width: min(31%, 410px);
  fill: none;
  stroke: var(--aeg-color-editor-accent-blue);
  stroke-width: 1;
  opacity: 0.18;
  mask-image: linear-gradient(135deg, var(--aeg-color-editor-canvas) 5%, transparent 90%);
  pointer-events: none;
}
html[data-theme='dark'] .ed-circuit {
  display: block;
}
.ed-circuit--top {
  inset: 0 0 auto auto;
  transform: rotate(180deg);
}
.ed-circuit--bottom {
  inset: auto auto 20px 0;
}
.ed-toolbar {
  position: absolute;
  top: 12px;
  left: var(--aeg-space-s3);
  max-width: calc(100% - 24px);
  z-index: 6;
}
/* 框选矩形按客户端坐标 fixed 定位（鼠标事件给的就是视口坐标），不随画布平移缩放。 */
.ed-marquee {
  position: fixed;
  z-index: 5;
  border: 1px solid var(--aeg-color-brand);
  background: color-mix(in srgb, var(--aeg-color-brand) 12%, transparent);
  pointer-events: none;
}
.ed-empty {
  position: absolute;
  top: 50%;
  left: 50%;
  z-index: 4;
  display: flex;
  flex-direction: column;
  align-items: center;
  gap: 8px;
  width: min(400px, calc(100% - 48px));
  padding: var(--aeg-space-s5);
  border: 1px solid var(--aeg-color-border);
  border-radius: var(--aeg-radius-xl);
  background: var(--aeg-color-overview-panel);
  box-shadow: var(--aeg-shadow-lg);
  margin: 0;
  transform: translate(-50%, -50%);
  text-align: center;
  pointer-events: none;
}
@media (min-width: 721px) {
  .ed-body.has-panel .ed-canvas {
    right: var(--aeg-editor-panel-width, 400px);
  }
}
.ed-resume {
  display: grid;
  grid-template-columns: minmax(0,1fr) auto;
  width: 100%;
  align-items: center;
  gap: 5px 10px;
  padding: 12px 14px;
  text-align: left;
  color: var(--aeg-color-text);
  background: linear-gradient(110deg,var(--aeg-color-brand-soft),var(--aeg-color-editor-panel));
  border: 1px solid var(--aeg-color-brand-line);
  border-radius: 12px;
  pointer-events: auto;
  cursor: pointer;
}
.ed-resume:hover { border-color: var(--aeg-color-brand); }
.ed-resume__name { overflow: hidden; text-overflow: ellipsis; white-space: nowrap; font-weight: 600; }
.ed-resume small { font-size: 12px; color: var(--aeg-color-text-secondary); }
.ed-resume__action { grid-row: 1 / 3; grid-column: 2; font-weight: 600; color: var(--aeg-color-brand-hover); }
.ed-empty__title {
  margin: 0;
  font-family: var(--aeg-font-display);
  font-size: var(--aeg-font-lg);
  font-weight: 700;
}
.ed-empty__desc {
  margin: 0;
  color: var(--aeg-color-text-secondary);
  font-size: var(--aeg-font-base);
  line-height: 1.7;
}
.ed-empty__actions {
  display: flex;
  flex-wrap: wrap;
  justify-content: center;
  gap: 8px;
  margin-top: 4px;
  pointer-events: all;
}
.ed-empty__btn {
  min-height: 38px;
  padding: 0 14px;
  border: 1px solid var(--aeg-color-border);
  border-radius: 8px;
  background: var(--aeg-color-editor-panel);
  color: var(--aeg-color-text-secondary);
  font: inherit;
  font-size: 12px;
  cursor: pointer;
}
.ed-empty__btn.is-primary {
  border-color: transparent;
  background: var(--aeg-color-brand);
  color: var(--aeg-color-text-inverse);
  font-weight: 600;
}
.ed-empty__btn:hover {
  border-color: var(--aeg-color-brand-line);
  color: var(--aeg-color-text);
}
.ed-empty__btn.is-primary:hover {
  background: var(--aeg-color-brand-hover);
  color: var(--aeg-color-text-inverse);
}
.ed-banners {
  position: absolute;
  top: 12px;
  left: 50%;
  z-index: 7;
  display: flex;
  flex-direction: column;
  align-items: center;
  gap: 6px;
  max-width: calc(100% - 320px);
  transform: translateX(-50%);
  pointer-events: none;
}
.ed-banner {
  display: flex;
  align-items: center;
  gap: 10px;
  max-width: 100%;
  margin: 0;
  padding: 6px 12px;
  border: 1px solid var(--aeg-color-border);
  border-radius: 10px;
  background: var(--aeg-color-editor-panel);
  box-shadow: var(--aeg-shadow-md);
  color: var(--aeg-color-text-secondary);
  font-size: 12px;
  pointer-events: all;
}
.ed-banner.is-todo {
  border-color: var(--aeg-color-brand-line);
  color: var(--aeg-color-brand-hover);
}
.ed-banner.is-bad {
  border-color: var(--aeg-tag-red-line);
  background: var(--aeg-tag-red-bg);
  color: var(--aeg-tag-red-text);
}
.ed-banner.is-warn {
  border-color: var(--aeg-tag-orange-line);
  background: var(--aeg-tag-orange-bg);
  color: var(--aeg-tag-orange-text);
}
.ed-banners.has-recovery {
  top: 66px;
  width: min(460px, 100%);
  max-width: calc(100% - 24px);
}
.ed-recovery { width: 100%; box-sizing: border-box; justify-content: space-between; line-height: 1.6; }
.ed-recovery strong { display: block; font-size: 13px; }
.ed-recovery__line { display: block; }
.ed-recovery .ed-banner__retry {
  min-height: 32px;
  padding: 4px 10px;
  border: 1px solid currentColor;
  border-radius: 8px;
  text-decoration: none;
}
.ed-banner__retry {
  flex: none;
  white-space: nowrap;
  padding: 0;
  border: none;
  background: transparent;
  color: inherit;
  font: inherit;
  font-weight: 600;
  text-decoration: underline;
  cursor: pointer;
}
.ed-banner__retry:disabled {
  opacity: 0.55;
  cursor: progress;
}
.ed-canvas :deep(.vue-flow__minimap) {
  right: 12px;
  bottom: 12px;
}
.ed-canvas :deep(.vue-flow__controls) {
  left: 12px;
  bottom: 12px;
}
@media (max-width: 900px) {
  .ed-banners {
    top: 62px;
    max-width: calc(100% - 24px);
  }
}
@media (max-width: 560px) {
  .ed-banners {
    inset-inline: var(--aeg-space-s3);
    max-width: none;
    transform: none;
  }
  .ed-banners.has-recovery { width: auto; max-width: none; }
  .ed-recovery > span { flex: 1 1 120px; }
  .ed-banner {
    flex-wrap: wrap;
  }
  .ed-canvas :deep(.vue-flow__minimap) {
    display: none;
  }
  .ed-empty {
    width: min(350px, calc(100% - 24px));
    padding: var(--aeg-space-s4);
  }
}
</style>

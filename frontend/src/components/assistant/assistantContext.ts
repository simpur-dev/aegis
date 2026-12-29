import { readWorkflowDeepLink } from '@/composables/workflow/urlState'
import { computed, inject, type InjectionKey, type Ref } from 'vue'
import { routeLocationKey, type LocationQuery, type RouteLocationNormalizedLoaded } from 'vue-router'

/** 内嵌入口复用全站的同一份抽屉、会话和焦点恢复逻辑。 */
export const assistantDrawerKey: InjectionKey<{
  open: Readonly<Ref<boolean>>
  toggle: (trigger: HTMLElement) => void
}> = Symbol('assistantDrawer')

const contexts = {
  warning: { pattern: /^wrn_[0-9a-f]{6,24}$/, label: '预警', verb: '解读预警', action: 'warning.explain', ask: (id: string) => '解释预警 ' + id },
  trace: { pattern: /^trc_[0-9a-f]{16}$/, label: '链路', verb: '追踪链路', action: 'chain.explain', ask: (id: string) => '解释链路 ' + id },
  task: { pattern: /^stu_[0-9a-f]{16}$/, label: '任务单元', verb: '查任务', action: 'task.get', ask: (id: string) => '查看任务单元 ' + id + ' 的详情' },
  run: { pattern: /^run_[0-9a-f]{16}$/, label: '研究任务', verb: '查进展', action: 'research.query', ask: (id: string) => '查询研究任务 ' + id },
  region: { pattern: /^\d{6}$/, label: '区划', verb: '查历史灾情', action: 'history.query', ask: (id: string) => id + ' 近十年哪种灾害最多' },
}
type Key = keyof typeof contexts

// 只带当前业务对象。数据集作业 run 和研究 run 属于不同的命名空间。
function selectedKey(name: RouteLocationNormalizedLoaded['name'], query: LocationQuery): Key | undefined {
  if (name === 'workflow') {
    const { instance, workflow, lineage } = readWorkflowDeepLink(query)
    return query.mode === 'research' && !instance && !workflow && !lineage ? 'run' : undefined
  }
  if (name === 'data-processing') return (['task', 'warning', 'trace'] as const).find(key => key in query)
  if (name === 'warnings') return 'warning'
  if (name === 'dashboard' || name === 'map') return 'warning' in query ? 'warning' : 'region'
  if (name === 'assistant') {
    const keys = (Object.keys(contexts) as Key[]).filter(key => key in query)
    return keys.length === 1 ? keys[0] : undefined
  }
  return undefined
}

export function assistantContext(name: RouteLocationNormalizedLoaded['name'], query: LocationQuery) {
  const key = selectedKey(name, query)
  if (!key) return
  const id = query[key]
  const spec = contexts[key]
  if (typeof id !== 'string' || !spec.pattern.test(id)) return
  return { key, id, label: spec.label, verb: spec.verb, action: spec.action, question: spec.ask(id) }
}

export function useAssistantContext() {
  const route = inject(routeLocationKey, null)
  const context = computed(() => route && assistantContext(route.name, route.query))
  const assistantTarget = computed(() => {
    const item = context.value
    return item ? { path: '/assistant', query: { [item.key]: item.id } } : '/assistant'
  })
  return { context, assistantTarget }
}

/** 只消去与下方区划字段完全相同的系统前后缀，地名和跨区信息保留。 */
export function compactWarningTitle(title: string, region: string): string {
  if (!region) return title
  const suffix = '（监测区域' + region + '）'
  const prefix = title.match(/^监测区域\s*([0-9A-Z]{6,24})\s*/u)
  if (prefix?.[1] === region) return title.slice(prefix[0].length) || '区域预警'
  return (title.endsWith(suffix) ? title.slice(0, -suffix.length) : title) || '区域预警'
}

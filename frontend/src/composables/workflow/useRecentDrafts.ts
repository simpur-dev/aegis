import { computed, shallowRef, watch } from 'vue'
import { operatorSeat } from '@/api/operatorSeat'
import { WORKFLOW_ID_PATTERN, type WorkflowDraft } from '@/utils/graph/document'

interface RecentDraft {
  id: string
  name: string
  updatedAt: string
  nodes: number
  revision: number
}

const limit = 5

// 本机的快捷入口只记服务端确认过的摘要，画布内容、备注和参数仍从原接口读取。
function readRecent(key: string): RecentDraft[] {
  try {
    const rows: unknown = JSON.parse(localStorage.getItem(key) ?? '[]')
    if (!Array.isArray(rows)) return []
    return rows.filter((row): row is RecentDraft =>
      row && typeof row.id === 'string' && WORKFLOW_ID_PATTERN.test(row.id) &&
      typeof row.name === 'string' && row.name.length <= 64 &&
      typeof row.updatedAt === 'string' && Number.isFinite(Date.parse(row.updatedAt)) &&
      Number.isSafeInteger(row.revision) && row.revision > 0 && Number.isSafeInteger(row.nodes) && row.nodes >= 0,
    ).slice(0, limit)
  } catch {
    return []
  }
}

export function useRecentDrafts() {
  const key = computed(() => 'aegis.workflow.recent.v1.' + operatorSeat.value)
  const recentDrafts = shallowRef(readRecent(key.value))
  watch(key, next => { recentDrafts.value = readRecent(next) }, { flush: 'sync' })

  function update(id: string, item?: RecentDraft) {
    const others = recentDrafts.value.filter(row => row.id !== id)
    const rows = item ? [item, ...others].slice(0, limit) : others
    recentDrafts.value = rows
    try {
      if (rows.length) localStorage.setItem(key.value, JSON.stringify(rows))
      else localStorage.removeItem(key.value)
    } catch {
      // 存储被禁用时，本页仍可继续使用。
    }
  }

  function rememberDraft(draft: WorkflowDraft) {
    update(draft.lineage_id, {
      id: draft.lineage_id, name: draft.document.name, updatedAt: draft.updated_at,
      revision: draft.revision, nodes: draft.document.nodes.length,
    })
  }

  return { recentDrafts, rememberDraft, forgetDraft: (id: string) => update(id) }
}

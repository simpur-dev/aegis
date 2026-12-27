import type { AssistantFrame } from '@/api/assistant'
import { OVERVIEW_SOURCE_LABELS, type OverviewSource } from '@/api/overview'
import { formatOperatingTime } from '@/utils/clock'

const sources = Object.keys(OVERVIEW_SOURCE_LABELS) as OverviewSource[]
const count = (n: unknown): n is number => typeof n === 'number' && Number.isSafeInteger(n) && n >= 0

/** 只有完整台账的统计才能生成分组。旧会话或不一致的帧继续显示服务端原文。 */
export function pendingOverview(frames: AssistantFrame[]) {
  const result = frames.find(frame => frame.type === 'result')
  const intent = frames.find(frame => frame.type === 'intent')
  if (result?.action !== 'warning.pending' || intent?.action !== result.action ||
    !intent.args || typeof intent.args !== 'object' || Array.isArray(intent.args) ||
    !Array.isArray(result.items) || !count(result.total) || result.count !== result.items.length ||
    result.total < result.items.length || typeof result.as_of !== 'string' ||
    !result.source_counts || typeof result.source_counts !== 'object') return
  const counts = result.source_counts as Record<string, unknown>
  const groups = sources.flatMap(key => {
    const value = counts[key]
    return count(value) ? [{ key, label: OVERVIEW_SOURCE_LABELS[key], value }] : []
  })
  if (groups.length !== sources.length || groups.reduce((sum, group) => sum + group.value, 0) !== result.total) return
  const { source, region_code: region, risk_level: risk } = intent.args
  if (source != null && !sources.some(key => key === source) ||
    region != null && (typeof region !== 'string' || !/^[0-9A-Z]{6,24}$/.test(region)) ||
    risk != null && risk !== 1 && risk !== 2) return
  const level = risk === 1 ? '红色' : risk === 2 ? '橙色' : '红橙'
  const filtered = groups.filter(group => source ? group.key === source :
    group.value || group.key === 'field' || group.key === 'drill')
  if (source && filtered[0]?.value !== result.total) return
  const limit = Math.min(result.total, 50)
  const regionCode = typeof region === 'string' ? region : ''
  const more = limit > result.items.length && (!regionCode || /^\d{6}$/.test(regionCode))
  return {
    title: (regionCode || '全平台') + ' · ' + level + '告警待确认',
    total: result.total,
    shown: result.items.length,
    at: formatOperatingTime(result.as_of),
    groups: filtered,
    regionCode,
    limit,
    question: more
      ? [regionCode, '最近 ' + limit + ' 条', (source ? filtered[0].label : '') + '待确认' + level + '告警'].filter(Boolean).join(' ')
      : '',
  }
}

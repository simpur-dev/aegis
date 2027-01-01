import type { OverviewReading, OverviewRisk, OverviewSelection, OverviewSnapshot, RegionBrief } from '@/api/overview'
import { HAZARD_LABELS, RISK_LABELS, type HazardType, type RiskLevel } from '@/api/types'
import { formatOperatingTime } from '@/utils/clock'

type Target = NonNullable<OverviewSelection>
export interface AttentionItem {
  target: Target
  level: RiskLevel
  reason: string
  at: string
}

// Keep the published grade. A chain assessment and a released warning aren't interchangeable.
export function attentionList(snapshot?: OverviewSnapshot | null): AttentionItem[] {
  if (!snapshot) return []
  const items: AttentionItem[] = []
  for (const row of snapshot.warnings.data?.items ?? []) {
    if (row.source_scope !== 'field' || !row.released_at || row.revoked_at || row.risk_level >= 5) continue
    for (const regionCode of row.region_codes) {
      items.push({
        target: { kind: 'warning', regionCode, warningId: row.warning_id },
        reason: (HAZARD_LABELS[row.hazard_type as HazardType] || row.hazard_type) + '预警',
        level: row.risk_level, at: row.released_at,
      })
    }
  }
  for (const risk of snapshot.risk.data?.items ?? []) {
    if (risk.is_mock || risk.risk_level >= 5) continue
    items.push({
      target: { kind: 'region', regionCode: risk.region_code }, level: risk.risk_level,
      reason: HAZARD_LABELS[risk.hazard_type] + (risk.degraded ? ' · 降级研判' : '研判'), at: risk.assessed_at || '',
    })
  }
  items.sort((a, b) => a.level - b.level
    || Number(b.target.kind === 'warning') - Number(a.target.kind === 'warning')
    || (Date.parse(b.at) || 0) - (Date.parse(a.at) || 0))
  const seen = new Set<string>()
  return items.filter(({ target }) => {
    if (!target.regionCode || seen.has(target.regionCode)) return false
    seen.add(target.regionCode)
    return true
  })
}

export function regionRisk(snapshot: OverviewSnapshot | null, code: string): OverviewRisk | undefined {
  const section = snapshot?.risk.data
  const result = section?.selected?.region_code === code ? section.selected : section?.items.find(row => row.region_code === code)
  return result && !result.is_mock ? result : undefined
}

export function regionWarnings(snapshot: OverviewSnapshot | null | undefined, code: string) {
  return (snapshot?.warnings.data?.items ?? []).filter(row =>
    row.source_scope === 'field' && !!row.released_at && !row.revoked_at && row.region_codes.includes(code))
}

export function regionReadings(snapshot: OverviewSnapshot | null | undefined, code: string) {
  return (snapshot?.monitor.data?.readings ?? []).filter(row => row.region_code === code)
}

export function readingText(reading: OverviewReading | undefined): string {
  if (!reading || reading.quality_flag === 'missing' || reading.value === null || !Number.isFinite(reading.value)) return '缺测'
  return [Number(reading.value.toFixed(2)), reading.unit].filter(value => value !== '').join(' ')
}

export function observationLabel(reading: OverviewReading, asOf?: string): string {
  const at = formatOperatingTime(reading.observed_at)
  const today = formatOperatingTime(asOf).slice(0, 10)
  const when = today === at.slice(0, 10) ? at.slice(11) : at.slice(0, 16)
  const gap = Date.parse(asOf || '') - Date.parse(reading.observed_at)
  const age = gap > 86400000 ? '距更新 ' + Math.floor(gap / 86400000) + ' 天' :
    gap >= 3600000 ? '距更新 ' + Math.floor(gap / 3600000) + ' 小时' : gap < 0 ? '时间待核实' : ''
  const quality = reading.quality_flag !== 'ok' && readingText(reading) !== '缺测' ? '质量待核验' : ''
  return [when, age, quality].filter(Boolean).join(' · ')
}

export type LiveTone = 'level' | 'none' | 'wait'
export interface LiveState { tone: LiveTone; text: string; level?: RiskLevel }
export interface BriefLive {
  risk: LiveState
  warnings: LiveState
  monitor: LiveState
  gaps: string[]
}

const WAIT_TEXT = '更新暂停'
const waiting = (text: string): LiveState => ({ tone: 'wait', text })
const missing = (text: string): LiveState => ({ tone: 'none', text })

// Live states for the briefing summary. Only a resolved scoped snapshot counts; a previous county's view is never reused.
export function briefLive(
  snapshot: OverviewSnapshot | null | undefined,
  code: string,
  options: { pending: boolean; paused: boolean },
): BriefLive {
  if (options.paused) return { risk: waiting(WAIT_TEXT), warnings: waiting(WAIT_TEXT), monitor: waiting(WAIT_TEXT), gaps: [] }
  const scoped = snapshot && snapshot.scope.region_code === code ? snapshot : undefined
  const pendingText = options.pending ? '查询中' : '等待数据'
  const gaps: string[] = []

  let riskState: LiveState
  const riskSection = scoped?.risk
  const risk = scoped ? regionRisk(scoped, code) : undefined
  if (risk && risk.risk_level < 5) {
    riskState = {
      tone: 'level', level: risk.risk_level,
      text: `${HAZARD_LABELS[risk.hazard_type as HazardType] || risk.hazard_type} · ${RISK_LABELS[risk.risk_level]}`,
    }
  } else if (!scoped || (options.pending && !riskSection?.data)) {
    riskState = waiting(pendingText)
  } else if (riskSection?.status === 'unavailable' || !riskSection?.data) {
    riskState = waiting('现场研判暂不可用')
  } else if (risk) {
    riskState = missing('近期研判未标出风险')
  } else {
    riskState = missing('近期暂无现场研判')
    gaps.push('近期暂无现场研判')
  }

  let warningState: LiveState
  const warningsSection = scoped?.warnings
  const warnings = scoped ? regionWarnings(scoped, code) : []
  if (!scoped || (options.pending && !warningsSection?.data)) {
    warningState = waiting(pendingText)
  } else if (warningsSection?.status === 'unavailable' || !warningsSection?.data) {
    warningState = waiting('现场预警暂不可用')
  } else if (warnings.length) {
    const top = [...warnings].sort((a, b) => a.risk_level - b.risk_level)[0]!
    warningState = { tone: 'level', level: top.risk_level, text: `${warnings.length} 条现场预警` }
  } else {
    warningState = missing('未查到现场预警')
  }

  let monitorState: LiveState
  const monitorSection = scoped?.monitor
  const readings = scoped ? regionReadings(scoped, code) : []
  if (!scoped || (options.pending && !monitorSection?.data)) {
    monitorState = waiting(pendingText)
  } else if (monitorSection?.status === 'unavailable' || !monitorSection?.data) {
    monitorState = waiting('现场监测暂不可用')
  } else if (!readings.length) {
    monitorState = missing('暂无现场监测数据')
    gaps.push('暂无现场监测数据')
  } else if (readings.every(row => readingText(row) === '缺测')) {
    monitorState = missing('所列站点均缺测')
    gaps.push('所列站点均缺测')
  } else {
    monitorState = missing(`最新 ${readings.length} 个站点`)
  }
  return { risk: riskState, warnings: warningState, monitor: monitorState, gaps }
}

export function briefNarrative(brief: RegionBrief | undefined): string {
  if (!brief) return ''
  const parts: string[] = []
  const history = brief.history.data
  if (brief.history.status === 'ready' && history) {
    if (history.zero_classified) {
      parts.push('历史台账已识别事件 0 起，不能据此断定没有发生灾害')
    } else {
      const lead = `公路沿线台账近十年 ${history.total_events} 起`
        + (history.dominant_hazard ? `，以${history.dominant_hazard}为主` : '')
        + (history.peak_month ? `，${history.peak_month}记录最多` : '')
      parts.push(lead)
    }
  } else {
    parts.push('暂无历史灾害画像')
  }
  const terrain = brief.terrain.data
  if (brief.terrain.status === 'ready' && terrain) {
    const steep = Math.round((terrain.slope_bands.b30_45 + terrain.slope_bands.ge45) * 100)
    parts.push(`驻地周边 ${Number(terrain.radius_km.toFixed(1))} km 平均坡度 ${terrain.slope_deg.mean_deg.toFixed(1)}°，≥30° 占 ${steep}%`)
  } else {
    parts.push('暂无驻地周边地形摘要')
  }
  const precip = brief.precip.data
  if (brief.precip.status === 'ready' && precip && precip.years.length) {
    const years = precip.years.length > 1 ? `${precip.years[0]}–${precip.years[precip.years.length - 1]}` : precip.years[0]
    parts.push(`历史降水档案覆盖 ${years} 年（${precip.complete_months}/${precip.months} 个完整月）`)
  } else if (brief.precip.status === 'empty') {
    parts.push('历史降水档案未覆盖该县区')
  } else if (brief.precip.status === 'unavailable') {
    parts.push('历史降水档案暂不可用')
  }
  return parts.join('；') + '。'
}

export function briefGaps(brief: RegionBrief | undefined, live: BriefLive): string[] {
  return [...new Set([...(brief?.gaps ?? []), ...live.gaps].filter(Boolean))]
}

export function gapListText(gaps: string[]): string {
  return gaps.reduce((text, gap) => !text ? gap : text + (/[。；;！？.!?]$/.test(text) ? '' : '；') + gap, '')
}

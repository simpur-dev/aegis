import type { OverviewReading, OverviewRisk, OverviewSelection, OverviewSnapshot } from '@/api/overview'
import { HAZARD_LABELS, type HazardType, type RiskLevel } from '@/api/types'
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

import axios from 'axios'
import type { LocationQueryRaw } from 'vue-router'

import type { StationDto } from '@/api/map'
import { OPERATOR_HEADER, operatorSeat } from '@/api/operatorSeat'
import { installServiceToken } from '@/api/serviceToken'
import type { HazardType, RiskLevel, TelemetryReading, WarningRecord } from '@/api/types'

export interface OverviewSection<T> {
  status: 'ready' | 'empty' | 'unavailable'
  as_of: string | null
  data: T | null
  reason?: string | null
}

export type OverviewSource = 'field' | 'drill' | 'replay' | 'unverified'
export type OverviewInboxKind = 'alerts' | 'workflows' | 'assignments'
export interface OverviewInboxSelection { kind: OverviewInboxKind; source: OverviewSource }
export type OverviewSourceCounts = Record<OverviewSource, number>
export const OVERVIEW_SOURCE_LABELS: Record<OverviewSource, string> = {
  field: '现场', drill: '演练', replay: '历史回放', unverified: '来源待核实',
}

export interface OverviewInboxItem {
  id: string
  title: string
  source: OverviewSource
  created_at: string
  status: string
  region_code: string | null
  level: RiskLevel | null
  workflow_id: string | null
}

export interface OverviewInboxPreview { total: number; items: OverviewInboxItem[] }

export interface CountyRain {
  station_id: string
  latitude: number
  longitude: number
  source: string
  dataset: string
  months: { month: string; days: number; expected: number; mm: number | null }[]
}

export interface OverviewCounty {
  code: string
  name: string
  prefecture: string
  latitude: number
  longitude: number
  code_conflict: boolean
  archive: CountyRain | null
}

export interface RegionDirectory {
  counties: OverviewCounty[]
  as_of: string
  source: string
  archive_available: boolean
}

export interface SeatTasks {
  operator_id: string
  source_counts: OverviewSourceCounts
  items: { warning_id: string; title: string; updated_at: string; source: OverviewSource; amount: number }[]
}

export interface BriefSection<T> {
  status: 'ready' | 'empty' | 'unavailable'
  reason?: string | null
  data?: T | null
}

export interface BriefHazardCount { hazard: string; label: string; count: number }

export interface BriefHistory {
  total_events: number
  events: BriefHazardCount[]
  dominant_hazard?: string | null
  peak_month?: string | null
  peak_year?: string | null
  potential_sites?: number | null
  glc_landslides?: number | null
  sources: string[]
  surveyed_at?: string | null
  window: string
  disclaimer: string
  note?: string | null
  zero_classified: boolean
}

export interface BriefTerrain {
  latitude: number
  longitude: number
  radius_km: number
  elevation_m: { min: number; max: number; mean: number; median: number }
  slope_deg: { mean_deg: number; median_deg: number; p90_deg: number; max_deg: number }
  slope_bands: { lt15: number; b15_30: number; b30_45: number; ge45: number }
  valid_cells: number
  missing_cells: number
  slope_cells: number
  tiles: string[]
  source: string
  method: string
  window_note: string
  computed_at?: string | null
}

export interface BriefLiterature {
  document: string
  title: string
  publication: string
  locator: string
  section: string
  topic: string
  application: string
  scope: 'reference_only'
}

export interface BriefPrecip {
  station_id: string
  source: string
  dataset: string
  years: string[]
  months: number
  complete_months: number
  days: number
}

export interface BriefSource { name: string; note: string }

export interface RegionBrief {
  region_code: string
  name: string
  prefecture: string
  code_conflict: boolean
  generated_at: string
  history: BriefSection<BriefHistory>
  terrain: BriefSection<BriefTerrain>
  literature: BriefSection<BriefLiterature[]>
  precip: BriefSection<BriefPrecip>
  gaps: string[]
  sources: BriefSource[]
}

export type OverviewWarning = WarningRecord & { source_scope?: OverviewSource; revoked_at?: string | null }

export interface OverviewReading extends Omit<TelemetryReading, 'value' | 'ingested_at'> {
  value: number | null
  ingested_at: string | null
}

export interface OverviewMapFeature {
  kind: 'station' | 'region' | 'warning'
  id: string
  region_code: string | null
  lon: number | null
  lat: number | null
}

export interface OverviewRisk {
  region_code: string
  region_name?: string | null
  hazard_type: HazardType
  risk_level: RiskLevel
  confidence: number
  is_mock: boolean
  degraded: boolean
  assessed_at?: string | null
  disclaimer?: string
  trace_id: string
  warning_id?: string | null
  rationale?: string
}

export interface OverviewSnapshot {
  assignments?: OverviewSection<SeatTasks>
  scope: { region_code: string | null; metric: string | null; station_id?: string | null; risk_window: number }
  generated_at: string
  alerts: OverviewSection<{ urgent_count: number; urgent_drill_count: number; source_counts?: OverviewSourceCounts; field_level?: RiskLevel | null }>
  workflows: OverviewSection<{ waiting_count: number; source_counts?: OverviewSourceCounts }>
  risk: OverviewSection<{ items: OverviewRisk[]; drill_items?: OverviewRisk[]; field_regions_assessed?: number; unverified_regions?: number; selected?: OverviewRisk | null }>
  monitor: OverviewSection<{
    stations: StationDto[]
    readings: OverviewReading[]
    unlocated_count: number
    stations_truncated?: boolean
    selected_station_status?: 'outside_scope' | 'not_found' | 'selected' | null
    metrics: string[]
  }>
  warnings: OverviewSection<{
    items: OverviewWarning[]
    truncated?: boolean
    selected_status?: 'outside_scope' | 'not_found' | 'selected' | null
  }>
  map?: OverviewSection<{ features: OverviewMapFeature[]; feature_limit: number; truncated: boolean }>
}

export type OverviewSelection =
  | { kind: 'region'; regionCode: string }
  | { kind: 'station'; stationId: string; regionCode: string }
  | { kind: 'warning'; warningId: string; regionCode: string }
  | null

export interface OverviewScopeQuery {
  region_code?: string
  metric?: string
  station_id?: string
  warning_id?: string
}

export type OverviewWire = Pick<OverviewSnapshot, 'scope' | 'generated_at' | 'risk'> & {
  inbox: OverviewSection<Pick<OverviewSnapshot, 'alerts' | 'workflows' | 'assignments'>> | null
  monitoring: OverviewSnapshot['monitor']
  map: OverviewSection<{
    features: OverviewMapFeature[]
    feature_limit: number
    truncated: boolean
    warnings: OverviewSnapshot['warnings']
  }>
}

const http = axios.create({ baseURL: '/', timeout: 12_000 })
installServiceToken(http)

export async function fetchRegions(signal: AbortSignal): Promise<RegionDirectory> {
  const { data } = await http.get<RegionDirectory>('/api/v1/overview/regions', { signal })
  if (!Array.isArray(data?.counties)) throw new Error('区划目录不可用')
  return data
}

export async function fetchRegionBrief(regionCode: string, signal: AbortSignal): Promise<RegionBrief> {
  const { data } = await http.get<RegionBrief>(`/api/v1/overview/regions/${encodeURIComponent(regionCode)}/brief`, { signal })
  if (!data || data.region_code !== regionCode || !data.history || !data.terrain || !data.precip || !Array.isArray(data.sources)) {
    throw new Error('区域简报数据不完整')
  }
  return data
}

export async function fetchOverviewInbox(
  selection: { kind: Exclude<OverviewInboxKind, 'assignments'>; source: OverviewSource },
  signal: AbortSignal,
): Promise<OverviewSection<OverviewInboxPreview>> {
  const { data } = await http.get<OverviewSection<OverviewInboxPreview>>('/api/v1/overview/inbox', { signal, params: selection })
  return data
}

export async function fetchOverview(
  signal: AbortSignal,
  scope: OverviewScopeQuery = {},
  includeInbox = true,
): Promise<OverviewSnapshot> {
  const { data } = await http.get<OverviewWire | OverviewSnapshot>('/api/v1/overview', {
    signal, params: includeInbox ? scope : { ...scope, include_inbox: false },
    headers: includeInbox && operatorSeat.value ? { [OPERATOR_HEADER]: operatorSeat.value } : undefined,
  })
  if (!('monitoring' in data)) return data
  const unavailable = (section: OverviewSection<unknown> | null) => ({
    status: 'unavailable' as const, as_of: null, reason: section?.reason ?? null, data: null,
  })
  const map = data.map.data
  return {
    scope: data.scope,
    generated_at: data.generated_at,
    risk: data.risk,
    assignments: data.inbox?.data?.assignments ?? undefined,
    alerts: data.inbox?.data?.alerts ?? unavailable(data.inbox),
    workflows: data.inbox?.data?.workflows ?? unavailable(data.inbox),
    monitor: data.monitoring,
    warnings: map?.warnings ?? unavailable(data.map),
    map: { ...data.map, data: map ? { features: map.features, feature_limit: map.feature_limit, truncated: map.truncated } : null },
  }
}

function queryValue(value: unknown): string {
  return typeof value === 'string' && /^[\w.:-]{1,128}$/.test(value) ? value : ''
}

export function overviewSelection(query: Record<string, unknown>): OverviewSelection {
  const regionCode = queryValue(query.region)
  const warningId = queryValue(query.warning)
  const stationId = queryValue(query.station)
  if (warningId) return { kind: 'warning', warningId, regionCode }
  if (stationId) return { kind: 'station', stationId, regionCode }
  if (regionCode) return { kind: 'region', regionCode }
  return null
}

export function selectionQuery(selection: OverviewSelection): LocationQueryRaw {
  return {
    region: selection?.regionCode || undefined,
    station: selection?.kind === 'station' ? selection.stationId : undefined,
    warning: selection?.kind === 'warning' ? selection.warningId : undefined,
  }
}

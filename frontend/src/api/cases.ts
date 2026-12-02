import axios from 'axios'

import { installServiceToken } from '@/api/serviceToken'

export type CaseEpoch = 'before' | 'after' | 'difference'
export type CaseCamera = 'overview' | 'source' | 'channel' | 'coast'
export interface CaseLocation {
  lon: number
  lat: number
  height_m: number
}
export interface CasePreset {
  id: CaseCamera
  label: string
  target: CaseLocation
  heading: number
  pitch: number
  range_m: number
}
export interface ElevationReading {
  before_m: number | null
  after_m: number | null
}
export interface CaseProfilePoint extends ElevationReading {
  lon: number
  lat: number
  distance_m: number
  height_m: number
}
export interface CaseManifest {
  status: 'ready'
  id: 'atami-izusan'
  version: string
  event_at: string
  timezone: 'Asia/Tokyo'
  bounds: [west: number, south: number, east: number, north: number]
  anchor: CaseLocation
  presets: CasePreset[]
  epochs: Record<CaseEpoch, { label: string; captured_at: string | null; model: string; context_model?: string | null }>
  context?: { label: string; source_url: string; resolution_m: number; attribution: string } | null
  profile: { label: string; points: CaseProfilePoint[] }
  rain: {
    station: string; lon: number; lat: number; source_url: string; interval_minutes: number
    samples: { at: string; start: string; amount_mm: number | null; raw: string; source_url: string }[]
  } | null
  quality?: { impact_coverage_pct: number; held_out_p95_absolute_m: number; threshold_m: number }
  receipt: { dataset_id: 'atami-izusan-scene'; version: string }
  preview: string
  sample_grid: { url: string }
}
export interface TerrainSampleGrid {
  columns: number
  rows: number
  origin_x: number
  origin_y: number
  step_m: number
  block_size: number
  ecef_to_local: number[]
  threshold_m: number
}
export interface TerrainSampleBlock {
  width: number
  height: number
  before_m: Array<number | null>
  after_m: Array<number | null>
  difference_m: Array<number | null>
}

const http = installServiceToken(axios.create({ baseURL: '/', timeout: 15_000 }))

export const caseApi = {
  async atami(version: string | undefined, signal: AbortSignal): Promise<CaseManifest | { status: 'missing-version' | 'awaiting-publication'; reason: string }> {
    return (await http.get<Awaited<ReturnType<typeof caseApi.atami>>>('/api/v1/map/cases/atami-izusan', { params: { version }, signal })).data
  },
  async samples(url: string, signal: AbortSignal): Promise<TerrainSampleGrid> {
    return (await axios.get<TerrainSampleGrid>(url, { signal, timeout: 15_000 })).data
  },
  async block(url: string, signal: AbortSignal): Promise<TerrainSampleBlock> {
    return (await axios.get<TerrainSampleBlock>(url, { signal, timeout: 15_000 })).data
  },
}

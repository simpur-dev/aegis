import axios from 'axios'

import { OPERATOR_HEADER } from '@/api/operatorSeat'
import { installServiceToken } from '@/api/serviceToken'

const http = installServiceToken(axios.create({ baseURL: '/api/v1/datasets', timeout: 10_000 }))

export type Operation = 'validate' | 'clean' | 'import' | 'index' | 'replay'
export type ToolName = 'event-filter' | 'rain-filter' | 'rain-summary' | 'station-check' | 'schema-check'
export type JobStatus = 'queued' | 'running' | 'succeeded' | 'failed'

export interface Artifact {
  path: string
  role: string
  present: boolean
  sha256?: string
  rows?: number
  bytes?: number
}
export interface Active {
  version: string
  rows_count: number
  processing_batch: string
  imported_by: string
  indexed_by?: string
  model_id?: string
  missing?: number
  coverage?: { from?: string; to?: string; bbox?: number[] }
}
export interface Asset {
  id: string
  title: string
  group: string
  coverage: string
  kind: string
  version: string
  source: { name: string; landing_url?: string; citation?: string; retrieved_at?: string; original?: unknown }
  license: { id?: string; url?: string }
  files: Artifact[]
  recipe: string
  notes: string[]
  tools: ToolName[]
  tool_recipes?: Partial<Record<ToolName, ToolStep[]>>
  raw_paths: string[]
  originals: { path: string; present: boolean }[]
  research_only: boolean
  active?: Active
  operations: Operation[]
  index_ready: boolean
  index_reason?: string
}
export interface Catalog {
  items: Asset[]
  storage: 'memory' | 'postgres'
  unavailable?: string
  receipts?: { pending: number; failures: number; disk_error: boolean }
  embedding_model?: string
  strong_auth: boolean
  research: boolean
  runtime: { reports: Record<string, number>; sources: string[]; live_chain: boolean; simulation: boolean;
    memory?: string; memory_categories?: Record<string, string> }
}
export interface Step {
  id: string
  tool: string
  duration_ms: number
  input?: unknown
  output?: unknown
  errors: unknown[]
  kept?: number | null
  rejected?: number | null
}
export interface ArchiveEvent {
  record_id: string
  event_date: string
  hazard_type: 'landslide' | 'debris_flow'
}
export interface ArchiveReceipt extends ArchiveEvent {
  published: false
  case_ids: string[]
  suggested_level: number
  notice: string
  tasks: {task_unit_id: string; objective: string}[]
}
export interface LineageReport {
  items: Usage[]
  state?: string
  truncated?: boolean
  links?: {
    trace_id: string
    event_id: string
    warning_id?: string
    source_scope: string
    task_unit_ids: string[]
    archive?: ArchiveReceipt
    drill_source?: ArchiveEvent & {
      csv_record: number
      quality: string
      file: string
      sha256: string
      batch_id: string
      version: string
      suggested_level: number
      case_ids: string[]
    }
    recorded_triggers?: {rule_id: string; observed_at: string}[]
    workflow_receipt?: {instance_id: string; status: string; version: number}
  }[]
  batches?: {dataset_id: string; version: string; operation: Operation | 'ingest'; batch_id: string}[]
}
export interface RainEvidence {
  dataset_id: string
  version: string
  batch_id: string
  fingerprint: string
  aggregation: '24h' | '1h'
  value: number | null
  valid: number
  missing: number
  absent: number
  samples: { record_id: string; ordinal: number; file: string; quality: 'ok' | 'missing'; value: number | null;
    latitude?: number; longitude?: number }[]
}
export interface Batch {
  id: string
  operation: Operation
  status: JobStatus
  input_version: string
  requested_by: string
  created_at: string
  finished_at?: string
  error?: string
  steps?: Step[]
  result?: { version: string; rows?: number; trace?: { trace_id: string; warning_id?: string }; archive?: ArchiveReceipt }
  parameters?: { years?: number[]; region_code?: string; record_id?: string }
}
export interface ToolParameters {
  version: string
  tool: ToolName
  source: string | null
  region_code: string | null
  date_from: string | null
  date_to: string | null
  missing: 'keep' | 'drop'
  deduplicate: boolean
}
export interface ToolResult {
  parameters: ToolParameters
  files: Artifact[]
  counts: Record<string, number>
  missing_kept: number
  produced: number
  duration_ms: number
  steps: (ToolStep & { duration_ms: number })[]
  samples: { file: string; row: number; status: string; input: unknown; output: unknown; reason?: string }[]
  output_preview: Record<string, unknown>[]
}
export interface ToolStep {
  id: string
  label: string
  functions: { library: string; name: string; condition?: 'date' | 'deduplicate' | null }[]
  purpose: string
}
export interface Detail {
  archive_events?: (ArchiveEvent & {version: string})[]
  jobs: Batch[]
  versions: { version: string; created_by: string; rows_count: number }[]
  next_before?: string
  file_reason?: string | null
  scene_receipt?: {
    version: string
    executed_at: string
    originals: { file: string; sha256: string; source: string; catalog?: string; license?: string; bytes?: number }[]
    steps: { label: string; tools: string[]; duration_ms: number; input_sample?: unknown; output_sample?: unknown }[]
    artifacts?: { path: string; bytes: number; sha256: string }[]
  } | null
  file_receipt?: {
    version: string
    executed_at: string
    expected_frames: number
    actual_frames: number
    missing: number
    rejected: number
    originals: { file: string; sha256: string; source: string }[]
    steps: { label: string; functions: string[]; duration_ms: number; input_sample?: unknown; output_sample?: unknown }[]
  } | null
}
export interface Usage {
  relation?: 'direct' | 'chain'
  usage?: string
  batch_status?: string
  id?: number
  dataset_id: string
  batch_id?: string
  version: string
  trace_id: string
  stage: string
  agent?: string
  outcome: string
  evidence: Record<string, unknown>
}

const datasetPath = (id: string) => '/' + encodeURIComponent(id)
export const datasetApi = {
  rain: async (id: string, version: string, params: Record<string, string>, signal: AbortSignal) =>
    (await http.get<RainEvidence>(datasetPath(id) + '/versions/' + encodeURIComponent(version) + '/rain', { params, signal })).data,
  catalog: async (signal?: AbortSignal) => (await http.get<Catalog>('', { signal })).data,
  lineage: async (params: { trace_id?: string; warning_id?: string; task_id?: string }, signal?: AbortSignal) =>
    (await http.get<LineageReport>('/lineage', { params: { ...params, limit: 50 }, signal })).data,
  detail: async (id: string, signal?: AbortSignal, before?: string, version?: string) =>
    (await http.get<Detail>(datasetPath(id), { signal, params: { before, version } })).data,
  runTool: async (id: string, parameters: ToolParameters, signal: AbortSignal) =>
    (await http.post<ToolResult>(datasetPath(id) + '/tools', parameters, { signal, timeout: 30_000 })).data,
  exportTool: async (id: string, parameters: ToolParameters, signal: AbortSignal) =>
    (await http.post<Blob>(datasetPath(id) + '/tools', parameters, {
      signal, timeout: 30_000, params: { download: true }, responseType: 'blob',
    })).data,
  batch: async (id: string, job: string, signal?: AbortSignal) =>
    (await http.get<Batch>(datasetPath(id) + '/jobs/' + encodeURIComponent(job), { signal })).data,
  usage: async (id: string, signal?: AbortSignal, before?: number, trace?: string) =>
    (await http.get<{ items: Usage[]; next_before?: number }>(datasetPath(id) + '/consumption', { signal, params: { before, trace } })).data,
  records: async (id: string, version: string, after?: string, signal?: AbortSignal) =>
    (await http.get<{ items: Record<string, unknown>[]; next_after?: string }>(
      datasetPath(id) + '/versions/' + encodeURIComponent(version) + '/records', { signal, params: { after, limit: 5 } },
    )).data,
  submit: async (id: string, data: object, key: string, seat: string) =>
    (await http.post<Batch>(datasetPath(id) + '/jobs', data, {
      headers: { ...(key ? { 'X-Aegis-Operator-Key': key } : {}), ...(seat ? { [OPERATOR_HEADER]: seat } : {}) },
    })).data,
}

export function datasetError(error: unknown, fallback: string): string {
  if (!axios.isAxiosError(error)) return fallback
  const detail = error.response?.data?.detail
  if (typeof detail === 'string') return detail
  if (typeof detail?.message === 'string') return detail.message
  if (Array.isArray(detail)) return detail.map((item) => item.msg).join('，')
  return fallback
}

/**
 * api/fieldReports.ts 单测：路径、补充内容裁剪、错误还原，以及状态文案与补充上限对着后端源码核一遍。
 *
 * 手法同 `reports.spec.ts`：注入 axios 桩适配器，全程离线。
 */

import type { AxiosRequestConfig } from 'axios'
import axios, { AxiosError } from 'axios'
import { describe, expect, it } from 'vitest'

import type { FieldReportBoardDto, FieldReportDto } from './fieldReports'
import {
  createFieldReportsApiClient,
  FIELD_REPORT_ENDPOINTS,
  FIELD_REPORT_STATUS_LABELS,
  FIELD_REPORT_STATUS_ORDER,
  FieldReportApiError,
  SUPPLEMENT_LIMITS,
} from './fieldReports'
import { readRepoFile } from '@/testing/repoSource'

function clientWith(handler: (config: AxiosRequestConfig) => { status: number; data: unknown }) {
  const seen: AxiosRequestConfig[] = []
  const instance = axios.create({
    baseURL: '/',
    adapter: async (config) => {
      seen.push(config)
      const result = handler(config)
      if (result.status >= 400) {
        throw new AxiosError('request failed', 'ERR_BAD_REQUEST', config, {}, {
          status: result.status,
          statusText: 'error',
          headers: {},
          data: result.data,
          config,
        })
      }
      return { data: result.data, status: result.status, statusText: 'OK', headers: {}, config }
    },
  })
  return { client: createFieldReportsApiClient(instance), seen }
}

function report(overrides: Partial<FieldReportDto> = {}): FieldReportDto {
  return {
    report_id: 'rpt_0123456789abcdef',
    reporter: '巡护员扎西',
    region_code: '540402',
    region_name: '巴宜区',
    prefecture: '林芝市',
    code_conflict: false,
    note: '24小时累计降雨95毫米，沟道泥位抬升1.2米',
    hazard_hint: 'debris_flow',
    longitude: null,
    latitude: null,
    has_location: false,
    created_at: '2026-11-21T08:00:00.000Z',
    trace_id: 'trc_0123456789abcdef',
    event_id: 'evt_0123456789ab',
    warning_id: 'wrn_0123456789abcdef',
    hazard_type: 'debris_flow',
    risk_level: 1,
    confidence: 0.93,
    decided_by: 'rule',
    needs_review: false,
    chain_hazard_type: 'debris_flow',
    chain_risk_level: 1,
    chain_ok: true,
    task_count: 2,
    status: 'filed',
    status_label: '已受理',
    review: {
      required: false,
      state: 'not_required',
      instance_id: null,
      node_id: null,
      pending_node: null,
      instance_status: null,
      options: [],
      prompt: null,
      why: [],
      decision: null,
      reason: null,
      can_decide: false,
    },
    supplements: [],
    ...overrides,
  }
}

function board(items: FieldReportDto[] = [report()]): FieldReportBoardDto {
  return {
    items,
    count: items.length,
    total: items.length,
    window: 500,
    truncated: false,
    status_counts: { filed: items.length, needs_review: 0, reviewed: 0, review_unavailable: 0 },
    persistent: false,
    as_of: '2026-11-21T08:05:00.000Z',
  }
}

describe('现场信息客户端', () => {
  it('清单只带有值的查询参数，路径与方法正确', async () => {
    const { client, seen } = clientWith(() => ({ status: 200, data: board() }))
    const signal = new AbortController().signal
    const result = await client.list({ limit: 100 }, signal)
    expect(result.items).toHaveLength(1)
    expect(seen[0]?.url).toBe(FIELD_REPORT_ENDPOINTS.list)
    expect(seen[0]?.method).toBe('get')
    expect(seen[0]?.params).toEqual({ limit: 100 })
    expect(seen[0]?.signal).toBe(signal)

    await client.list({ region_code: '540402' })
    expect(seen[1]?.params).toEqual({ region_code: '540402' })
  })

  it('详情路径对编号转义', async () => {
    const { client, seen } = clientWith(() => ({ status: 200, data: report() }))
    const detail = await client.detail('rpt_0123456789abcdef')
    expect(detail.report_id).toBe('rpt_0123456789abcdef')
    expect(seen[0]?.url).toBe('/api/v1/field-reports/rpt_0123456789abcdef')
  })

  it('追加补充发 POST，作者与正文先裁空白再发', async () => {
    const { client, seen } = clientWith(() => ({ status: 201, data: report() }))
    await client.addSupplement('rpt_0123456789abcdef', { author: '  值班员卓玛  ', note: '  已到现场复核  ' })
    expect(seen[0]?.url).toBe('/api/v1/field-reports/rpt_0123456789abcdef/supplements')
    expect(seen[0]?.method).toBe('post')
    expect(JSON.parse(String(seen[0]?.data))).toEqual({ author: '值班员卓玛', note: '已到现场复核' })
  })

  it('后端对象 detail 的中文 message 原样到界面，判得清 404 / 409 / 503', async () => {
    const missing = clientWith(() => ({ status: 404, data: { detail: { code: 'E_FIELD_REPORT_NOT_FOUND', message: '现场信息不存在。' } } }))
    await expect(missing.client.detail('rpt_missing')).rejects.toMatchObject({ status: 404, code: 'E_FIELD_REPORT_NOT_FOUND', message: '现场信息不存在。' })
    try {
      await missing.client.detail('rpt_missing')
      throw new Error('应当抛错')
    } catch (error) {
      expect(error).toBeInstanceOf(FieldReportApiError)
      expect((error as FieldReportApiError).notFound).toBe(true)
      expect((error as FieldReportApiError).unavailable).toBe(false)
    }

    const limited = clientWith(() => ({ status: 409, data: { detail: { code: 'E_FIELD_REPORT_SUPPLEMENT_LIMIT', message: '该上报的补充已达到上限（200 条）。' } } }))
    try {
      await limited.client.addSupplement('rpt_0123456789abcdef', { author: '值班员', note: '补充' })
      throw new Error('应当抛错')
    } catch (error) {
      expect((error as FieldReportApiError).limitReached).toBe(true)
      expect((error as FieldReportApiError).message).toContain('上限')
    }

    const down = clientWith(() => ({ status: 503, data: { detail: { code: 'E_FIELD_REPORTS_UNAVAILABLE', message: '现场信息台账暂不可用。' } } }))
    try {
      await down.client.list()
      throw new Error('应当抛错')
    } catch (error) {
      expect((error as FieldReportApiError).unavailable).toBe(true)
    }
  })

  it('422 数组校验错误翻成带中文标签的原因', async () => {
    const { client } = clientWith(() => ({
      status: 422,
      data: { detail: [{ loc: ['query', 'limit'], msg: 'Input should be less than or equal to 200', type: 'less_than_equal' }] },
    }))
    await expect(client.list({ limit: 500 })).rejects.toMatchObject({
      status: 422,
      message: '条数（limit）：Input should be less than or equal to 200',
    })
  })

  it('返回形状不对时不装作空清单', async () => {
    const { client } = clientWith(() => ({ status: 200, data: { items: null } }))
    await expect(client.list()).rejects.toMatchObject({ message: '现场信息接口返回的清单格式不符' })
    const badDetail = clientWith(() => ({ status: 200, data: { report_id: 'rpt_x' } }))
    await expect(badDetail.client.detail('rpt_x')).rejects.toMatchObject({ message: '现场信息接口返回的记录格式不符' })
  })

  it('取消请求原样抛出，不被包装成接口故障', async () => {
    const instance = axios.create({
      baseURL: '/',
      adapter: async (config) => {
        throw new axios.CanceledError('canceled', config)
      },
    })
    const client = createFieldReportsApiClient(instance)
    try {
      await client.list({}, new AbortController().signal)
      throw new Error('应当抛错')
    } catch (error) {
      expect(error).not.toBeInstanceOf(FieldReportApiError)
      expect(axios.isCancel(error)).toBe(true)
    }
  })
})

describe('前后端契约对账', () => {
  it('状态文案与顺序对着后端 STATUS_LABELS', () => {
    const source = readRepoFile('backend', 'src', 'aegis', 'services', 'field_reports.py')
    const block = /STATUS_LABELS: dict\[str, str\] = \{([\s\S]*?)\n\}/.exec(source)?.[1]
    if (!block) throw new Error('后端 field_reports.py 找不到 STATUS_LABELS：写法变了，这条得跟着改')
    const backend = Object.fromEntries([...block.matchAll(/"([a-z_]+)": "([^"]+)"/g)].map((match) => [match[1], match[2]]))
    expect(FIELD_REPORT_STATUS_LABELS).toEqual(backend)
    expect([...FIELD_REPORT_STATUS_ORDER].sort()).toEqual(Object.keys(backend).sort())
    expect(FIELD_REPORT_STATUS_ORDER[0]).toBe('needs_review')
  })

  it('补充信息长度上限对着后端 SupplementIn', () => {
    const source = readRepoFile('backend', 'src', 'aegis', 'api', 'routers', 'field_reports.py')
    const field = (name: string) => {
      const match = new RegExp(`${name}: str = Field\\(min_length=(\\d+), max_length=(\\d+)\\)`).exec(source)
      if (!match) throw new Error(`后端 SupplementIn.${name} 的 min_length/max_length 解析不到`)
      return { min: Number(match[1]), max: Number(match[2]) }
    }
    expect(SUPPLEMENT_LIMITS.author).toEqual(field('author'))
    expect(SUPPLEMENT_LIMITS.note).toEqual(field('note'))
  })
})

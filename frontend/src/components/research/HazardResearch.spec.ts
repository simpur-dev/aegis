/**
 * 智能体研究视图的展示契约（阶段 12 增量）：
 * 土地覆盖、河网/冰川矢量、遥感多时相变化三张卡只复述后端真实字段，
 * 并保留"卫星产品 / 空间证据 / 只给差值不解释"的口径。
 */

import { mount } from '@vue/test-utils'
import { beforeEach, describe, expect, it, vi } from 'vitest'

import type { HazardWorkflowReport } from '@/api/hazards'

import HazardResearch from './HazardResearch.vue'

const report: HazardWorkflowReport = {
  event_id: 'EVT-12',
  hazard_type: 'landslide',
  region: '波密',
  task_status: 'completed',
  agent_status: { data_agent: 'success' },
  human_review_required: false,
  final_report: {
    event_id: 'EVT-12',
    hazard_type: 'landslide',
    task_type: 'full_analysis',
    region: '波密',
    analysis_time: '2026-12-21T00:00:00Z',
    task_status: 'completed',
    finished_at: '2026-12-21T00:10:00Z',
    agent_status: { data_agent: 'success' },
    results_present: { data_agent: true },
    execution_summary: {
      execution_plan: ['data_agent'],
      completed_agents: ['data_agent'],
      failed_agents: [],
      skipped_agents: [],
      retry_counts: {},
      total_retries: 0,
      feedback_loop_count: 0,
      agent_call_log: [],
    },
    error_history: [],
    human_review_required: false,
    feedback_review: { feedback_loop_count: 0, max_feedback_loops: 2, rerun_plan: [], decisions: [], note: '' },
    mock_disclosure: {},
    capability_limits: [],
    summary_text: '',
    evidence_summary: {
      historical_case_count: 0,
      land_cover: {
        provider: 'ESA WorldCover 2021 v200',
        license: 'CC BY 4.0',
        product_year: 2021,
        resolution_m: 10,
        window_radius_m: 1000,
        valid_pixel_ratio: 0.98,
        class_fractions: { tree_cover: 0.6, grassland: 0.3 },
        limitations: ['2021 年产品，不代表当前地表覆盖'],
      },
      vectors: {
        available: true,
        checked_at: '2026-12-21T00:00:00+00:00',
        query: {
          region: '波密',
          radius_km: 10,
          point: { matched_name: '波密县', latitude: 29.86, longitude: 95.77, point_kind: 'administrative_center' },
        },
        sources: {
          hydrorivers: {
            name: 'HydroRIVERS v1.0',
            version: 'v1.0',
            license: 'HydroSHEDS 许可协议',
            crs: 'EPSG:4326',
            available: true,
            feature_count_total: 1428959,
            feature_count_in_window: 55,
            read_status: 'ok',
            validation: { invalid_geometry_count: 0, window_truncated: false },
          },
        },
        semantics_note: '本模块只提供数据可用性与覆盖范围，不构成任何灾害结论。',
      },
      remote_sensing: {
        provider: 'Sentinel-2 L2A',
        item_id: 'S2A_2026',
        acquisition_time: '2026-12-01T04:00:00Z',
        cloud_cover: 5,
        window_radius_m: 1000,
        valid_pixel_ratio: 0.9,
        ndvi: { mean: 0.4, median: 0.42 },
        ndsi: { mean: 0.1, median: 0.05 },
        ndwi: { mean: -0.2, median: -0.2 },
        change: {
          available: true,
          span_days: 120,
          earlier: { item_id: 'S2A_2026_early', acquisition_time: '2026-08-01T04:00:00Z', cloud_cover: 12 },
          later: { item_id: 'S2A_2026', acquisition_time: '2026-12-01T04:00:00Z', cloud_cover: 5 },
          delta: {
            ndvi: { mean: -0.05, median: -0.04 },
            ndsi: { mean: 0.3, median: 0.28 },
            ndwi: { mean: 0, median: 0 },
            scl_class_fractions: { snow_ice: 0.25, vegetation: -0.2 },
          },
          note: '只给两期统计量的差值（后期 − 前期）；不构成变化解释、趋势判断或灾害结论。',
        },
      },
    },
  },
  error_message: '',
  data_result: {},
  risk_result: {},
  simulation_result: {},
  warning_result: {},
  feedback_result: {},
}

vi.mock('@/api/hazards', async (importOriginal) => {
  const actual = await importOriginal<typeof import('@/api/hazards')>()
  return {
    ...actual,
    preflightHazardWorkflow: () => '',
    toHazardWorkflowBody: () => ({}),
    runHazardWorkflow: vi.fn(async () => report),
    uploadHazardImage: vi.fn(),
    deleteHazardImage: vi.fn(),
  }
})

const passthrough = (name: string) => ({
  name,
  template: '<div><slot /></div>',
})

vi.mock('@/api/hazardsRuns', async importOriginal => ({
  ...await importOriginal<typeof import('@/api/hazardsRuns')>(),
  listHazardRuns: vi.fn(async () => ({ runs: [] })),
}))

const STUBS = {
  RouterLink: passthrough('RouterLink'),
  'a-button': {
    name: 'a-button',
    template: '<button v-bind="$attrs" @click="$emit(\'click\', $event)"><slot /></button>',
  },
  // 其余 antd 组件在本用例里不参与断言：给个透传壳，避免"解析不到组件"的告警盖住真告警
  'a-select': passthrough('a-select'),
  'a-input': passthrough('a-input'),
  'a-textarea': passthrough('a-textarea'),
  'a-checkbox': passthrough('a-checkbox'),
  'a-modal': passthrough('a-modal'),
  'a-spin': passthrough('a-spin'),
  'a-alert': passthrough('a-alert'),
}

async function renderWithReport() {
  const wrapper = mount(HazardResearch, { global: { stubs: STUBS }, attachTo: document.body })
  // These fixtures exercise the original full-workflow cards, not a scoped offline study.
  await wrapper.get('[aria-label="研究目标"] button').trigger('click')
  await wrapper.find('[data-testid="research-run"]').trigger('click')
  await new Promise((resolve) => setTimeout(resolve, 0))
  await wrapper.vm.$nextTick()
  return wrapper
}

// 这个视图有 2000 行模板，全量并行跑时首帧渲染可能超过默认 5s：给足超时，不放宽任何断言。
const TIMEOUT = 30_000

describe('研究视图：土地覆盖 / 矢量 / 多时相变化', () => {
  beforeEach(() => {
    // jsdom 没有 scrollIntoView；run() 在渲染后会调用它
    Element.prototype.scrollIntoView = () => {}
  })

  it('土地覆盖卡只复述产品口径与限制', async () => {
    const wrapper = await renderWithReport()
    const card = wrapper.find('[data-testid="research-land-cover"]')

    expect(card.exists()).toBe(true)
    expect(card.text()).toContain('ESA WorldCover 2021 v200')
    expect(card.text()).toContain('2021')
    expect(card.text()).toContain('tree_cover')
    expect(card.text()).toContain('2021 年产品，不代表当前地表覆盖')
  }, TIMEOUT)

  it('矢量卡给出覆盖范围与读取质量，并保留"不构成灾害结论"', async () => {
    const wrapper = await renderWithReport()
    const card = wrapper.find('[data-testid="research-vectors"]')

    expect(card.exists()).toBe(true)
    expect(card.text()).toContain('HydroRIVERS v1.0')
    expect(card.text()).toContain('55')
    expect(card.text()).toContain('ok')
    expect(card.text()).toContain('不构成任何灾害结论')
  }, TIMEOUT)

  it('多时相变化卡只给差值与间隔天数', async () => {
    const wrapper = await renderWithReport()
    const card = wrapper.find('[data-testid="research-rs-change"]')

    expect(card.exists()).toBe(true)
    expect(card.text()).toContain('120')
    expect(card.text()).toContain('-0.04')
    expect(card.text()).toContain('不构成变化解释')
  }, TIMEOUT)

  it('没有第二期影像时如实说明原因，不编造差值', async () => {
    const original = report.final_report.evidence_summary!.remote_sensing!.change
    report.final_report.evidence_summary!.remote_sensing!.change = {
      available: false,
      reason: '没有与主影像间隔 ≥ 15 天的第二期可用影像',
    }
    try {
      const wrapper = await renderWithReport()
      expect(wrapper.find('[data-testid="research-rs-change"]').exists()).toBe(false)
      const card = wrapper.find('[data-testid="research-rs-change-unavailable"]')
      expect(card.exists()).toBe(true)
      expect(card.text()).toContain('没有与主影像间隔')
    } finally {
      report.final_report.evidence_summary!.remote_sensing!.change = original
    }
  }, TIMEOUT)
})

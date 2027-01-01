import { flushPromises, mount } from '@vue/test-utils'
import { nextTick, ref } from 'vue'
import { createMemoryHistory, createRouter, RouterView } from 'vue-router'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'

import { api } from '@/api/client'
import { fetchOverview, fetchOverviewInbox, fetchRegionBrief, fetchRegions, type OverviewRisk, type OverviewSnapshot, type RegionBrief, type RegionDirectory } from '@/api/overview'
import { operatorSeat } from '@/api/operatorSeat'
import type { StreamEvent } from '@/composables/useEventStream'
import DashboardView from '@/views/DashboardView.vue'

vi.mock('@/api/overview', async (importOriginal) => ({
  ...await importOriginal<typeof import('@/api/overview')>(),
  fetchOverview: vi.fn(),
  fetchRegions: vi.fn(),
  fetchOverviewInbox: vi.fn(),
  fetchRegionBrief: vi.fn(),
}))
vi.mock('@/api/client', () => ({ api: { agents: vi.fn() } }))
vi.mock('@/views/MapView.vue', () => ({
  default: {
    props: ['snapshot', 'selection'],
    emits: ['ready', 'select'],
    mounted(this: { $emit: (event: string) => void }) { this.$emit('ready') },
    template: '<button data-testid="map-target" @click="$emit(\'select\', { kind: \'station\', stationId: \'STA1\', regionCode: \'540121\' })">{{ selection?.regionCode }}</button>',
  },
}))
vi.mock('@/views/MonitorView.vue', () => ({
  default: { props: ['regionCode'], template: '<div data-testid="monitor-body">{{ regionCode }}</div>' },
}))
const stream = { events: ref<StreamEvent[]>([]), connected: ref(false) }
vi.mock('@/composables/useEventStream', () => ({ useEventStream: () => stream }))

const STAMP = '2026-11-30T02:35:00Z'
const PRIORITY: OverviewRisk = {
  region_code: '540121', hazard_type: 'landslide', risk_level: 1, confidence: 0.82,
  is_mock: false, degraded: false, trace_id: 'trc_sample',
}

function snapshot(): OverviewSnapshot {
  return {
    scope: { region_code: null, metric: null, risk_window: 20 },
    generated_at: STAMP,
    risk: { status: 'ready', as_of: STAMP, data: { items: [PRIORITY] } },
    alerts: { status: 'ready', as_of: STAMP, data: { urgent_count: 3, urgent_drill_count: 1, field_level: 2,
      source_counts: { field: 2, drill: 1, replay: 0, unverified: 0 } } },
    workflows: { status: 'ready', as_of: STAMP, data: { waiting_count: 3,
      source_counts: { field: 2, drill: 0, replay: 0, unverified: 1 } } },
    monitor: { status: 'ready', as_of: STAMP, data: {
      stations: [{ station_id: 'STA1', name_zh: '站点一', region_code: '540121' }],
      readings: [{ station_id: 'STA1', region_code: '540121', metric: 'rain_10min', value: 0, unit: 'mm',
        observed_at: STAMP, ingested_at: STAMP, source: 'test', quality_flag: 'ok' }],
      metrics: ['rain_10min'], unlocated_count: 1, stations_truncated: false,
    } },
    warnings: { status: 'empty', as_of: STAMP, data: { items: [] } },
  }
}

function briefFixture(regionCode = '540402', overrides: Partial<RegionBrief> = {}): RegionBrief {
  return {
    region_code: regionCode, name: regionCode === '540424' ? '波密县' : '巴宜区', prefecture: '林芝市', code_conflict: false,
    generated_at: STAMP,
    history: { status: 'ready', data: {
      total_events: 14, events: [{ hazard: 'rockfall', label: '崩塌', count: 12 }, { hazard: 'debris_flow', label: '泥石流', count: 2 }],
      dominant_hazard: '崩塌', peak_month: '7月', peak_year: '2021年', potential_sites: 3, glc_landslides: null,
      sources: ['sciencedb-road-census'], surveyed_at: '2026-11-21T10:46:44Z', window: '近 10 年（2013-01-01 起）',
      disclaimer: '公路沿线台账统计（非全县面覆盖）；先验供研判参考，不得据此抬等级',
      note: '年份和月份统计包含灾种未明确的已发生记录。', zero_classified: false,
    } },
    terrain: { status: 'ready', data: {
      latitude: 29.65, longitude: 94.36, radius_km: 8,
      elevation_m: { min: 2957, max: 4931, mean: 3590.4, median: 3590 },
      slope_deg: { mean_deg: 20.67, median_deg: 19.5, p90_deg: 38.98, max_deg: 62.1 },
      slope_bands: { lt15: 0.3973, b15_30: 0.2819, b30_45: 0.2871, ge45: 0.0337 },
      valid_cells: 310960, missing_cells: 0, slope_cells: 310000, tiles: ['N29E094'],
      source: 'Mapzen Terrain Tiles / Skadi · AWS Open Data · 1 arc-second',
      method: 'Horn 3×3 坡度（度）；1 角秒（约 30 m）格网；窗口内全部有效格点参与统计，空洞不插值。',
      window_note: '以县域行政中心点为圆心、半径 8 km；非全县范围。', computed_at: STAMP,
    } },
    literature: { status: 'ready', data: [{
      document: 'general', title: '西藏自治区地质灾害危险性评估报告编制及审查技术要求（试行）', publication: '导入的试行文本',
      locator: '转换版第 25 页', section: '第二章 4.1 地质灾害类型特征', topic: '崩塌调查要素',
      application: '核查危岩位置和堆积体记录。', scope: 'reference_only',
    }] },
    precip: { status: 'ready', data: {
      station_id: 'PR-540121-01', source: 'CHM_PRE V2.1.1', dataset: 'precip-daily',
      years: ['2020', '2021', '2022'], months: 36, complete_months: 36, days: 1096,
    } },
    gaps: [], sources: [{ name: '区划目录', note: 'test' }, { name: '历史灾害画像', note: 'test' }],
    ...overrides,
  }
}

async function render(path = '/dashboard', options: { main?: boolean } = {}) {
  const empty = { template: '<span />' }
  const router = createRouter({
    history: createMemoryHistory(),
    routes: [
      { path: '/dashboard', name: 'dashboard', component: DashboardView },
      { path: '/map', name: 'map', component: empty },
      ...['/assistant', '/monitor', '/workflow', '/warnings', '/map/cases/atami-izusan', '/data-processing'].map((path) => ({ path, component: empty })),
    ],
  })
  await router.push(path)
  const wrapper = mount(options.main ? { template: '<div class="main-content"><RouterView /></div>' } : RouterView, {
    global: { plugins: [router], stubs: { 'a-drawer': true, 'a-button': { template: '<button><slot name="icon" /><slot /></button>' } } },
  })
  await flushPromises()
  return { wrapper, router }
}

beforeEach(() => {
  vi.mocked(fetchRegions).mockReset().mockResolvedValue({ as_of: STAMP, source: 'test', counties: [], archive_available: true })
  vi.mocked(fetchOverview).mockReset().mockResolvedValue(snapshot())
  vi.mocked(api.agents).mockReset().mockResolvedValue({ online: 0, items: [], gateway_counters: {} })
  vi.mocked(fetchOverviewInbox).mockReset().mockResolvedValue({ status: 'empty', as_of: STAMP, data: { total: 0, items: [] } })
  vi.mocked(fetchRegionBrief).mockReset().mockImplementation((code: string) => Promise.resolve(briefFixture(code)))
  stream.events.value = []
  stream.connected.value = false
  Object.defineProperty(document, 'visibilityState', { value: 'visible', configurable: true })
})
afterEach(() => { vi.useRealTimers() })

describe('态势总览', () => {
  it('目录尚在加载时输入区名并回车，唯一结果就绪后选中，原始月降水零值和缺测分开显示', async () => {
    let finish!: (directory: RegionDirectory) => void
    vi.mocked(fetchRegions).mockImplementationOnce(() => new Promise(resolve => { finish = resolve }))
    const sample = snapshot()
    sample.scope.region_code = '540402'
    sample.risk.data!.items = []
    sample.risk.data!.selected = { ...PRIORITY, region_code: '540424', rationale: '另一区域的旧结论' }
    vi.mocked(fetchOverview).mockResolvedValue(sample)
    const { wrapper, router } = await render()
    const input = wrapper.get('[aria-label="查询区域"]')
    await input.setValue('巴宜')
    await input.trigger('keydown', { key: 'Enter' })
    finish({ as_of: STAMP, source: 'test', archive_available: true, counties: [{
      name: '巴宜区', code: '540402', prefecture: '林芝市', latitude: 29.65, longitude: 94.36, code_conflict: false,
      archive: {
        station_id: 'PR-540121-01', source: 'CHM_PRE', dataset: 'precip-daily', latitude: 29.638, longitude: 94.368,
        months: [{ month: '2022-01', days: 31, expected: 31, mm: 0 }, { month: '2022-02', days: 26, expected: 28, mm: null }],
      },
    }] })
    await flushPromises()
    expect(router.currentRoute.value.query).toEqual({ region: '540402' })
    const detail = wrapper.get('[aria-label="选中对象"]')
    expect(detail.text()).not.toContain('另一区域的旧结论')
    expect(detail.text()).toContain('0.00 mm')
    await detail.get('[aria-label="2月，缺测"]').trigger('click')
    expect(detail.text()).toContain('2 月 · 缺测')
    expect(detail.get('[href*="/assistant"]').attributes('href')).toBe('/assistant?region=540402')
    expect(detail.find('[href*="dataset=precip-daily"]').exists()).toBe(true)
    expect(wrapper.find('[data-testid="map-target"]').exists()).toBe(false)
    wrapper.unmount()
  })

  it('个人任务按来源展开并直达预警，切换席位立即清空旧明细', async () => {
    const sample = snapshot()
    const seat = 'duty-01'
    operatorSeat.value = seat
    sample.assignments = { status: 'ready', as_of: STAMP, data: {
      operator_id: seat, source_counts: { field: 0, replay: 0, unverified: 0, drill: 2 },
      items: [{ source: 'drill', warning_id: 'wrn_alpha', updated_at: STAMP, amount: 2, title: '甲席专属' }],
    } }
    vi.mocked(fetchOverview).mockResolvedValue(sample)
    const { wrapper } = await render()
    try {
      await wrapper.get('[data-testid="inbox-assignments-drill"]').trigger('click')
      expect(wrapper.get('#overview-inbox-details').text()).toContain('甲席专属')
      expect(wrapper.get('.inbox-rows a').attributes('href')).toBe('/warnings?warning=wrn_alpha#handling')
      expect(fetchOverviewInbox).not.toHaveBeenCalled()
      operatorSeat.value = 'duty-02'
      await flushPromises()
      expect(wrapper.text()).not.toContain('甲席专属')
      expect(wrapper.find('#overview-inbox-details').exists()).toBe(false)
    } finally {
      wrapper.unmount()
      operatorSeat.value = ''
    }
  })

  it('上报窗口入场时立即按 Escape 仅关闭窗口，保留当前区域', async () => {
    const { wrapper, router } = await render('/dashboard?region=540424')
    const action = wrapper.get('[aria-label="区域操作"] button')
    await action.trigger('click')
    await action.trigger('keydown', { key: 'Escape' })
    await flushPromises()
    expect(router.currentRoute.value.query).toEqual({ region: '540424' })
    expect(wrapper.find('[data-testid="overview-selection"]').exists()).toBe(true)
    wrapper.unmount()
  })

  it('现场关注按等级合并相同区划，过滤演练、撤回和无来源记录', async () => {
    const sample = snapshot()
    sample.risk.data!.items = [PRIORITY, { ...PRIORITY, region_code: '555555', is_mock: true }]
    const warning = {
      warning_id: 'wrn_active', event_id: 'evt', trace_id: 'trc', title_zh: '现场测试', hazard_type: PRIORITY.hazard_type,
      risk_level: PRIORITY.risk_level, body_zh: '', released_at: STAMP, region_codes: ['540121', '540424'], generated_at: STAMP,
      deliveries: [], audiences: [], channels: [], translation_pending: false, source_scope: 'field' as const,
    }
    sample.warnings = { status: 'ready', as_of: STAMP, data: { items: [
      { ...warning, warning_id: 'wrn_drill', region_codes: ['111111'], source_scope: 'drill' },
      { ...warning, warning_id: 'wrn_old', region_codes: ['222222'], revoked_at: STAMP },
      { ...warning, warning_id: 'wrn_unknown', region_codes: ['333333'], source_scope: 'unverified' },
      warning,
    ] } }
    vi.mocked(fetchOverview).mockResolvedValue(sample)
    const { wrapper, router } = await render()
    const rows = wrapper.findAll('[aria-label="现场优先关注区域"] button')
    expect(rows).toHaveLength(2)
    expect(rows[1]!.text()).toContain('540424')
    await rows[1]!.trigger('click')
    await flushPromises()
    expect(router.currentRoute.value.query).toEqual({ warning: 'wrn_active', region: '540424' })
    wrapper.unmount()
  })

  it('首屏从单个快照读到风险和待办，手机上按需挂载地图与监测', async () => {
    const { wrapper } = await render()
    expect(fetchOverview).toHaveBeenCalledTimes(1)
    expect(wrapper.get('#risk-map h2').text()).toContain('区域风险地图')
    expect(wrapper.find('#risk-map [aria-labelledby="overview-objects-title"]').exists()).toBe(true)
    expect(wrapper.get('[data-testid="alert-banner"]').text()).toContain('现场2条')
    expect(wrapper.get('[data-testid="inbox-alerts-drill"]').text()).toContain('演练1条')
    expect(wrapper.get('[data-testid="inbox-workflows-unverified"]').text()).toContain('来源待核实1条')
    expect(wrapper.get('[data-testid="dashboard-todos"]').text()).toContain('2')
    expect(fetchOverviewInbox).not.toHaveBeenCalled()
    expect(wrapper.get('[href="/map/cases/atami-izusan"]').text()).toContain('热海伊豆山')
    expect(wrapper.find('[data-testid="map-target"]').exists()).toBe(false)
    expect(wrapper.find('[data-testid="monitor-body"]').exists()).toBe(false)
    await wrapper.get('.overview-map__open').trigger('click')
    await vi.dynamicImportSettled()
    await flushPromises()
    expect(wrapper.find('[data-testid="map-target"]').exists()).toBe(true)
    wrapper.unmount()
  })

  it('在页内切换待办明细，工单只显示待核签并可直达实例', async () => {
    vi.mocked(fetchOverviewInbox).mockResolvedValueOnce({ status: 'ready', as_of: STAMP, data: { total: 1, items: [{
      id: 'wrn_1', region_code: '540121', title: '滑坡演练告警', level: 1, source: 'drill', status: 'raised',
      workflow_id: null, created_at: STAMP,
    }] } }).mockResolvedValueOnce({ status: 'ready', as_of: STAMP, data: { total: 1, items: [{
      id: 'wfi_waiting', workflow_id: 'wf_review', status: 'waiting', level: null,
      created_at: STAMP, title: '巡查待核签', region_code: '540121', source: 'field',
    }] } })
    const { wrapper, router } = await render()
    const alertCard = wrapper.get('[data-testid="inbox-alerts-drill"]')
    const workCard = wrapper.get('[data-testid="dashboard-todos"]')
    await alertCard.trigger('click')
    await flushPromises()
    expect(alertCard.attributes('aria-expanded')).toBe('true')
    expect(wrapper.get('#overview-inbox-details').text()).toContain('滑坡演练告警')
    expect(wrapper.get('.inbox-row').attributes('href')).toBe('/warnings?warning=wrn_1#handling')
    expect(fetchOverviewInbox).toHaveBeenCalledWith({ kind: 'alerts', source: 'drill' }, expect.any(AbortSignal))
    await workCard.trigger('click')
    await vi.dynamicImportSettled()
    await flushPromises()
    expect(router.currentRoute.value.path).toBe('/dashboard')
    expect(alertCard.attributes('aria-expanded')).toBe('false')
    expect(workCard.attributes('aria-expanded')).toBe('true')
    expect(vi.mocked(fetchOverviewInbox).mock.calls[0][1].aborted).toBe(true)
    expect(wrapper.findAll('[aria-label="现场 · 待核签工单"] li')).toHaveLength(1)
    expect(wrapper.get('[aria-label="现场 · 待核签工单"] a').attributes('href')).toBe('/workflow?instance=wfi_waiting&workflow=wf_review')
    const signal = vi.mocked(fetchOverviewInbox).mock.calls[1][1]
    await workCard.trigger('click')
    expect(workCard.attributes('aria-expanded')).toBe('false')
    expect(signal.aborted).toBe(true)
    wrapper.unmount()
  })

  it('演练记录只在演练明细中展示，未研判与研判无风险分开显示', async () => {
    const sample = snapshot()
    sample.risk.data = { items: [], field_regions_assessed: 0, drill_items: [{ ...PRIORITY, is_mock: true }] }
    vi.mocked(fetchOverview).mockResolvedValueOnce(sample)
      .mockResolvedValueOnce({ ...sample, risk: { ...sample.risk, data: { items: [], field_regions_assessed: 1 } } })
    const { wrapper } = await render()
    expect(wrapper.get('#risk-map').text()).toContain('近期暂无现场研判')
    expect(wrapper.find('.inbox-drill').exists()).toBe(false)
    await wrapper.get('[data-inbox-key="alerts:drill"]').trigger('click')
    expect(wrapper.get('.inbox-drill a').attributes('href')).toContain('trace=trc_sample')
    await wrapper.get('[data-testid="dashboard-refresh"]').trigger('click')
    await flushPromises()
    expect(wrapper.get('#risk-map').text()).toContain('近期研判未标出风险')
    wrapper.unmount()
  })

  it('精确读取旧预警，未找到时有明确提示，清除后回到总览', async () => {
    const sample = snapshot()
    sample.warnings.data!.selected_status = 'not_found'
    vi.mocked(fetchOverview).mockResolvedValueOnce(sample)
    const { wrapper, router } = await render('/dashboard?warning=wrn_legacy&region=540121')
    expect(fetchOverview).toHaveBeenCalledWith(expect.any(AbortSignal), expect.objectContaining({ warning_id: 'wrn_legacy' }))
    expect(wrapper.get('[aria-label="选中对象"]').text()).toContain('未查到这条预警')
    await wrapper.get('[aria-label="清除选择"]').trigger('click')
    await flushPromises()
    expect(router.currentRoute.value.query).toEqual({})
    expect(wrapper.find('[aria-label="选中对象"]').exists()).toBe(false)
    wrapper.unmount()
  })

  it('在线卡从注册表取数，刷新失败时保留并标记上次的结果', async () => {
    vi.mocked(api.agents).mockResolvedValueOnce({
      online: 1,
      items: [{
        agent_id: 'assess.mock01', agent_type: 'assess', version: 'mock-1.0.0', healthy: true,
        inflight: 0, max_concurrency: 4, served: 2, failed: 0, idle_seconds: 1,
        capabilities: ['regional_assessment'], hazard_types: ['landslide'],
      }],
      gateway_counters: {},
    }).mockRejectedValueOnce(new Error('registration unavailable'))
    const { wrapper } = await render()
    expect(wrapper.get('[data-testid="agent-panel-summary"]').text()).toBe('在线 1 / 1')
    expect(wrapper.get('[data-testid="agent-panel"]').text()).toContain('1 个模拟智能体')
    await wrapper.get('[data-testid="dashboard-refresh"]').trigger('click')
    await flushPromises()
    expect(wrapper.get('[data-testid="agent-panel-summary"]').text()).toBe('上次在线 1 / 1')
    expect(wrapper.get('[data-testid="agent-panel"]').text()).toContain('更新暂停')
    wrapper.unmount()
  })

  it('用户选择双向联动，深链与浏览器返回可恢复选择', async () => {
    const { wrapper, router } = await render('/dashboard?region=540121#risk-map')
    await vi.dynamicImportSettled()
    await flushPromises()
    expect(wrapper.get('[data-testid="map-target"]').text()).toBe('540121')
    await wrapper.get('[data-testid="map-target"]').trigger('click')
    await flushPromises()
    expect(router.currentRoute.value.query).toEqual({ station: 'STA1', region: '540121' })
    expect(wrapper.get('[aria-label="选中对象"]').text()).toContain('站点一')
    expect(wrapper.get('[aria-label="选中对象"]').text()).toContain('0 mm')
    expect(wrapper.get('[aria-label="选中对象"]').text()).toContain('此站坐标未登记')
    expect(fetchOverview).toHaveBeenCalledTimes(2)
    expect(fetchOverview).toHaveBeenLastCalledWith(expect.any(AbortSignal), {
      region_code: '540121', station_id: 'STA1', metric: undefined,
    })
    router.back()
    await flushPromises()
    expect(router.currentRoute.value.query).toEqual({ region: '540121' })
    expect(wrapper.get('[aria-label="区域风险"] button').attributes('aria-pressed')).toBe('true')
    wrapper.unmount()
  })

  it('旧监测锚点展开明细并还原区划筛选', async () => {
    const { wrapper } = await render('/dashboard?region=540121#monitor')
    await vi.dynamicImportSettled()
    await flushPromises()
    expect(wrapper.get('[data-testid="monitor-body"]').text()).toBe('540121')
    expect(wrapper.find('[data-testid="map-target"]').exists()).toBe(false)
    wrapper.unmount()
  })

  it('范围改变会中止在途请求，较晚结束的旧快照不会盖过新范围', async () => {
    let releaseOld: (value: OverviewSnapshot) => void = () => { throw new Error('fixture not initialized') }
    const old = new Promise<OverviewSnapshot>((resolve) => { releaseOld = resolve })
    vi.mocked(fetchOverview).mockImplementationOnce(() => old)
    const { wrapper, router } = await render('/dashboard?region=540221')
    const oldSignal = vi.mocked(fetchOverview).mock.calls[0]?.[0]
    await router.push('/dashboard?region=540121&station=STA1')
    await flushPromises()
    expect(oldSignal?.aborted).toBe(true)
    releaseOld({ ...snapshot(), monitor: { status: 'empty', as_of: STAMP, data: null } })
    await flushPromises()
    expect(wrapper.get('[aria-label="选中对象"]').text()).toContain('站点一')
    expect(wrapper.get('[aria-label="选中对象"]').text()).toContain('0 mm')
    wrapper.unmount()
  })

  it('接口部分失败时保留旧值及旧采样时刻', async () => {
    const unavailable = { ...snapshot(), risk: { status: 'unavailable' as const, as_of: null, data: null } }
    vi.mocked(fetchOverview).mockResolvedValueOnce(snapshot()).mockResolvedValueOnce(unavailable)
    const { wrapper } = await render()
    const updated = wrapper.get('[data-testid="dashboard-updated"]').text()
    await wrapper.get('[data-testid="dashboard-refresh"]').trigger('click')
    await flushPromises()
    expect(wrapper.get('[data-testid="dashboard-error"]').text()).toContain('上次读取结果')
    expect(wrapper.get('[data-testid="dashboard-updated"]').text()).toContain('10:35')
    expect(updated).toContain('10:35')
    expect(wrapper.get('[aria-label="区域风险"]').text()).toContain('540121')
    wrapper.unmount()
  })

  it('首个快照失败时显示暂无数据并允许手动重试', async () => {
    vi.mocked(fetchOverview).mockRejectedValueOnce(new Error('offline'))
    const { wrapper } = await render()
    expect(wrapper.get('[data-testid="dashboard-error"]').text()).toContain('暂不可用')
    expect(wrapper.get('[data-testid="dashboard-todos"]').text()).toContain('—')
    await wrapper.get('[data-testid="dashboard-refresh"]').trigger('click')
    await flushPromises()
    expect(wrapper.get('[data-testid="dashboard-todos"]').text()).toContain('2')
    wrapper.unmount()
  })

  it('合并事件触发的更新，在页面不可见时暂停轮询，离开时清理定时器', async () => {
    vi.useFakeTimers({ toFake: ['setInterval', 'clearInterval', 'setTimeout', 'clearTimeout'] })
    const { wrapper } = await render()
    const event = { subject: 'alert', trace_id: 'trc_demo', payload: {}, ts: STAMP }
    stream.events.value = [event]
    await nextTick()
    stream.events.value = [{ ...event, trace_id: 'trc_demo_2' }]
    await nextTick()
    await vi.advanceTimersByTimeAsync(500)
    expect(fetchOverview).toHaveBeenCalledTimes(2)
    Object.defineProperty(document, 'visibilityState', { value: 'hidden', configurable: true })
    await vi.advanceTimersByTimeAsync(15_000)
    expect(fetchOverview).toHaveBeenCalledTimes(2)
    wrapper.unmount()
    Object.defineProperty(document, 'visibilityState', { value: 'visible', configurable: true })
    await vi.advanceTimersByTimeAsync(15_000)
    expect(fetchOverview).toHaveBeenCalledTimes(2)
  })

  it('区域简报随选区加载，切换区划时旧简报与迟到响应不会串用', async () => {
    let releaseFirst!: (brief: RegionBrief) => void
    let releaseSecond!: (brief: RegionBrief) => void
    vi.mocked(fetchRegionBrief).mockImplementation((code: string) => new Promise<RegionBrief>((resolve) => {
      if (code === '540402') releaseFirst = resolve
      else releaseSecond = resolve
    }))
    const { wrapper, router } = await render('/dashboard?region=540402')
    expect(fetchRegionBrief).toHaveBeenCalledWith('540402', expect.any(AbortSignal))
    const firstSignal = vi.mocked(fetchRegionBrief).mock.calls[0]![1]
    expect(wrapper.get('[data-testid="region-brief"]').text()).toContain('正在读取')
    await router.push('/dashboard?region=540424')
    await flushPromises()
    expect(firstSignal.aborted).toBe(true)
    releaseFirst(briefFixture('540402'))
    await flushPromises()
    expect(wrapper.get('[data-testid="region-brief"]').text()).not.toContain('14 起')
    expect(wrapper.get('[data-testid="region-brief"]').text()).toContain('正在读取')
    const bomi = briefFixture('540424')
    releaseSecond(briefFixture('540424', { history: { status: 'ready', data: {
      ...bomi.history.data!, total_events: 47,
      events: [{ hazard: 'debris_flow', label: '泥石流', count: 30 }, { hazard: 'rockfall', label: '崩塌', count: 17 }],
      dominant_hazard: '泥石流',
    } } }))
    await flushPromises()
    expect(wrapper.get('[data-testid="brief-facts"]').text()).toContain('47 起')
    expect(wrapper.get('[data-testid="brief-facts"]').text()).toContain('以泥石流为主')
    wrapper.unmount()
  })

  it('区域简报读取失败可原地重试，重试前保留已读取的内容', async () => {
    const { wrapper } = await render('/dashboard?region=540402')
    await flushPromises()
    expect(wrapper.get('[data-testid="brief-facts"]').text()).toContain('14 起')
    const updated = briefFixture('540402')
    updated.terrain = { status: 'ready', data: {
      ...updated.terrain.data!, slope_deg: { mean_deg: 31.2, median_deg: 30, p90_deg: 45, max_deg: 70 },
    } }
    vi.mocked(fetchRegionBrief).mockRejectedValueOnce(new Error('down')).mockResolvedValueOnce(updated)
    await wrapper.get('[data-testid="dashboard-refresh"]').trigger('click')
    await flushPromises()
    const brief = wrapper.get('[data-testid="region-brief"]')
    expect(brief.text()).toContain('区域简报更新失败，显示上次读取结果')
    expect(wrapper.get('[data-testid="brief-facts"]').text()).toContain('20.7°')
    await brief.get('.brief__notice button').trigger('click')
    await flushPromises()
    expect(wrapper.get('[data-testid="brief-facts"]').text()).toContain('31.2°')
    expect(wrapper.get('[data-testid="region-brief"]').text()).not.toContain('更新失败')
    wrapper.unmount()
  })

  it('手机上选区后简报到达时回到区划详情顶部，用户已开始滚动则不再调整', async () => {
    const scroll = vi.fn()
    const original = HTMLElement.prototype.scrollIntoView
    HTMLElement.prototype.scrollIntoView = scroll
    try {
      let release!: (brief: RegionBrief) => void
      vi.mocked(fetchRegionBrief).mockImplementation(() => new Promise<RegionBrief>((resolve) => { release = resolve }))
      const { wrapper, router } = await render('/dashboard', { main: true })
      await router.push('/dashboard?region=540402')
      await flushPromises()
      release(briefFixture('540402'))
      await flushPromises()
      expect(scroll).toHaveBeenCalledTimes(1)
      expect((scroll.mock.instances[0] as HTMLElement).dataset.testid).toBe('overview-selection')
      expect(scroll).toHaveBeenCalledWith({ block: 'start' })
      wrapper.unmount()

      scroll.mockReset()
      vi.mocked(fetchRegionBrief).mockImplementation(() => new Promise<RegionBrief>((resolve) => { release = resolve }))
      const second = await render('/dashboard', { main: true })
      await second.router.push('/dashboard?region=540424')
      await flushPromises()
      second.wrapper.get('.main-content').element.dispatchEvent(new Event('wheel'))
      release(briefFixture('540424'))
      await flushPromises()
      expect(scroll).not.toHaveBeenCalled()
      second.wrapper.unmount()
    } finally {
      HTMLElement.prototype.scrollIntoView = original
    }
  })
})

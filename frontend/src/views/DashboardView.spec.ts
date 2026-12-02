import { flushPromises, mount } from '@vue/test-utils'
import { nextTick, ref } from 'vue'
import { createMemoryHistory, createRouter, RouterView } from 'vue-router'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'

import { api } from '@/api/client'
import type { AlertDto } from '@/api/alerts'
import { fetchOverview, type OverviewRisk, type OverviewSnapshot } from '@/api/overview'
import type { InstanceDetail } from '@/api/workflow/contract'
import type { StreamEvent } from '@/composables/useEventStream'
import DashboardView from '@/views/DashboardView.vue'

vi.mock('@/api/overview', async (importOriginal) => ({
  ...await importOriginal<typeof import('@/api/overview')>(),
  fetchOverview: vi.fn(),
}))
vi.mock('@/api/client', () => ({ api: { agents: vi.fn() } }))
const listWorkflows = vi.hoisted(() => vi.fn())
vi.mock('@/api/workflow/client', () => ({ createDefaultWorkflowClient: () => ({ instances: listWorkflows }) }))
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
const alertLedger = { urgentCards: ref<AlertDto[]>([]), syncing: ref(false), syncError: ref(''), refresh: vi.fn() }
vi.mock('@/composables/useAlerts', () => ({ useAlerts: () => alertLedger }))

const STAMP = '2026-11-30T02:35:00Z'
const PRIORITY: OverviewRisk = {
  region_code: '540121', hazard_type: 'landslide', risk_level: 1, confidence: 0.82,
  is_mock: true, degraded: false, trace_id: 'trc_sample',
}

function snapshot(): OverviewSnapshot {
  return {
    scope: { region_code: null, metric: null, risk_window: 20 },
    generated_at: STAMP,
    risk: { status: 'ready', as_of: STAMP, data: { items: [PRIORITY] } },
    alerts: { status: 'ready', as_of: STAMP, data: { urgent_count: 3, urgent_drill_count: 1 } },
    workflows: { status: 'ready', as_of: STAMP, data: { waiting_count: 2 } },
    monitor: { status: 'ready', as_of: STAMP, data: {
      stations: [{ station_id: 'STA1', name_zh: '站点一', region_code: '540121' }],
      readings: [{ station_id: 'STA1', region_code: '540121', metric: 'rain_10min', value: 0, unit: 'mm',
        observed_at: STAMP, ingested_at: STAMP, source: 'test', quality_flag: 'ok' }],
      metrics: ['rain_10min'], unlocated_count: 1, stations_truncated: false,
    } },
    warnings: { status: 'empty', as_of: STAMP, data: { items: [] } },
  }
}

async function render(path = '/dashboard') {
  const empty = { template: '<span />' }
  const router = createRouter({
    history: createMemoryHistory(),
    routes: [
      { path: '/dashboard', name: 'dashboard', component: DashboardView },
      { path: '/map', name: 'map', component: empty },
      ...['/assistant', '/monitor', '/workflow', '/map/cases/atami-izusan', '/data-processing'].map((path) => ({ path, component: empty })),
    ],
  })
  await router.push(path)
  const wrapper = mount(RouterView, {
    global: { plugins: [router], stubs: { 'a-drawer': true, 'a-button': { template: '<button><slot name="icon" /><slot /></button>' } } },
  })
  await flushPromises()
  return { wrapper, router }
}

beforeEach(() => {
  vi.mocked(fetchOverview).mockReset().mockResolvedValue(snapshot())
  vi.mocked(api.agents).mockReset().mockResolvedValue({ online: 0, items: [], gateway_counters: {} })
  listWorkflows.mockReset().mockResolvedValue({ count: 0, items: [] })
  alertLedger.urgentCards.value = []
  alertLedger.refresh.mockClear()
  stream.events.value = []
  stream.connected.value = false
  Object.defineProperty(document, 'visibilityState', { value: 'visible', configurable: true })
})
afterEach(() => { vi.useRealTimers() })

describe('态势总览', () => {
  it('首屏从单个快照读到风险和待办，手机上按需挂载地图与监测', async () => {
    const { wrapper } = await render()
    expect(fetchOverview).toHaveBeenCalledTimes(1)
    expect(wrapper.get('#risk-map h2').text()).toContain('区域风险地图')
    expect(wrapper.find('#risk-map [aria-labelledby="overview-objects-title"]').exists()).toBe(true)
    expect(wrapper.get('[data-testid="alert-banner"]').text()).toContain('3')
    expect(wrapper.get('[data-testid="dashboard-todos"]').text()).toContain('2')
    expect(listWorkflows).not.toHaveBeenCalled()
    expect(alertLedger.refresh).not.toHaveBeenCalled()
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
    alertLedger.urgentCards.value = [{
      alert_id: 'alert1', warning_id: 'wrn_1', region_code: '540121', title: '滑坡演练告警', level: 1, drill: true, status: 'raised',
      ack_by: null, ack_at: null, assigned_to: null, snooze_until: null, escalated_at: null, created_at: STAMP,
    }]
    const waiting: InstanceDetail = {
      instance_id: 'wfi_waiting', workflow_id: 'wf_review', workflow_version: 1, lineage_id: 'wf_review',
      trace_id: 'trc_workflow', status: 'waiting', error: null, preview: false, preview_id: null,
      created_at: STAMP, finished_at: null, payload: { note: '演练巡查待核签', region_code: '540121', is_drill: true },
      results: {}, nodes: [], graph: { nodes: [], edges: [], positions: {} },
    }
    listWorkflows.mockResolvedValue({ count: 2, items: [waiting, { ...waiting, instance_id: 'wfi_done', status: 'completed' }] })
    const { wrapper, router } = await render()
    const alertCard = wrapper.get('[data-testid="alert-banner"]')
    const workCard = wrapper.get('[data-testid="dashboard-todos"]')
    await alertCard.trigger('click')
    expect(alertCard.attributes('aria-expanded')).toBe('true')
    expect(wrapper.get('#overview-inbox-details').text()).toContain('滑坡演练告警')
    expect(listWorkflows).not.toHaveBeenCalled()
    await workCard.trigger('click')
    await vi.dynamicImportSettled()
    await flushPromises()
    expect(router.currentRoute.value.path).toBe('/dashboard')
    expect(alertCard.attributes('aria-expanded')).toBe('false')
    expect(workCard.attributes('aria-expanded')).toBe('true')
    expect(wrapper.findAll('[aria-label="待核签工单列表"] li')).toHaveLength(1)
    expect(wrapper.get('[aria-label="待核签工单列表"] a').attributes('href')).toBe('/workflow?instance=wfi_waiting&workflow=wf_review')
    const signal = listWorkflows.mock.calls[0][0] as AbortSignal
    await workCard.trigger('click')
    expect(workCard.attributes('aria-expanded')).toBe('false')
    expect(signal.aborted).toBe(true)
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
})

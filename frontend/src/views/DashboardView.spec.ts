import { flushPromises, mount } from '@vue/test-utils'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { routeLocationKey } from 'vue-router'

import api from '@/api/client'
import type { ChainSummary, RiskLevel } from '@/api/types'
import { workflowApi } from '@/api/workflow'
import DashboardView from '@/views/DashboardView.vue'

vi.mock('@/api/client', () => ({ default: { events: vi.fn() } }))
vi.mock('@/api/workflow', () => ({ workflowApi: { instances: vi.fn() } }))
vi.mock('@/views/MapView.vue', () => ({
  default: { props: { embedded: Boolean }, template: '<div v-if="embedded" data-testid="embedded-map" />' },
}))
vi.mock('@/views/MonitorView.vue', () => ({
  default: {
    props: ['regionCode', 'refreshKey'],
    template: '<div data-testid="embedded-monitor">{{ regionCode }} / {{ refreshKey }}</div>',
  },
}))
vi.mock('@/composables/useEventStream', async () => {
  const { ref } = await import('vue')
  return { useEventStream: () => ({ events: ref([]) }) }
})
vi.mock('@/composables/useAlerts', async () => {
  const { ref } = await import('vue')
  return {
    useAlerts: () => ({
      urgentCards: ref([{ warning_id: 'wrn_1' }]),
      urgentDrillCount: ref(1),
      lastSyncAt: ref(1),
      syncError: ref(''),
    }),
  }
})

const stubs = {
  RouterLink: { props: ['to'], template: '<a :data-to="to"><slot /></a>' },
  'a-button': { template: '<button><slot name="icon" /><slot /></button>' },
}

function render() {
  return mount(DashboardView, { global: { stubs, provide: { [routeLocationKey]: { hash: '' } } } })
}

function chain(level?: RiskLevel, region = '540121'): ChainSummary {
  return {
    trace_id: 'trc_sample',
    event_id: 'evt_sample',
    ok: true,
    acted: level !== undefined,
    stages: [],
    errors: [],
    degradations: [],
    task_units: ['stu_540121_fixture'],
    risk: level === undefined ? null : {
      hazard_type: 'landslide', region_code: region, risk_level: level, confidence: .82, rationale: '固定测试样本',
    },
  }
}

beforeEach(() => {
  vi.mocked(api.events).mockReset().mockResolvedValue({ items: [] })
  vi.mocked(workflowApi.instances).mockReset().mockResolvedValue({ items: [], count: 0 })
  Object.defineProperty(document, 'visibilityState', { value: 'visible', configurable: true })
})

afterEach(() => {
  vi.useRealTimers()
})

describe('合并后的值班首页', () => {
  it('同屏展示风险、监测和待办入口', async () => {
    vi.mocked(workflowApi.instances).mockResolvedValue({
      items: [{ status: 'waiting' }, { status: 'waiting' }, { status: 'succeeded' }],
      count: 3,
    } as Awaited<ReturnType<typeof workflowApi.instances>>)
    const wrapper = render()
    await vi.dynamicImportSettled()
    await flushPromises()
    expect(wrapper.get('[data-testid="dashboard-terrain"]').text()).toContain('风险区域 0')
    expect(wrapper.get('#risk-map').get('h2').text()).toBe('区域风险地图')
    expect(wrapper.get('#risk-map').find('[data-testid="embedded-map"]').exists()).toBe(true)
    expect(wrapper.get('#monitor').attributes('aria-label')).toBe('现场监测')
    expect(wrapper.get('[data-testid="dashboard-todos"]').text()).toContain('2')
    expect(wrapper.get('[data-testid="alert-banner"]').attributes('data-to')).toBe('/assistant')
    expect(wrapper.get('[data-testid="dashboard-drill"]').attributes('data-to')).toBe('/monitor#drill')
    expect(wrapper.text()).not.toMatch(/智能体在线状态|事件处置记录|实时动态/)
    wrapper.unmount()
  })

  it('点选风险区域后把区划交给监测筛选', async () => {
    vi.mocked(api.events).mockResolvedValue({ items: [chain(1)] })
    const wrapper = render()
    await flushPromises()
    await wrapper.get('.terrain-preview__region').trigger('click')
    expect(wrapper.get('[data-testid="embedded-monitor"]').text()).toBe('540121 / 0')
    expect(wrapper.get('.terrain-preview__region').attributes('aria-pressed')).toBe('true')
    wrapper.unmount()
  })

  it('按各区域最新研判展示，未定级链路不产生假区域', async () => {
    vi.mocked(api.events).mockResolvedValue({ items: [chain(1), chain(), chain(5), chain(2, '540221')] })
    const wrapper = render()
    await flushPromises()
    const terrain = wrapper.get('[data-testid="dashboard-terrain"]')
    expect(terrain.text()).toContain('风险区域 1')
    expect(terrain.text()).toContain('540221')
    expect(terrain.text()).not.toContain('540121')
    wrapper.unmount()
  })

  it('只在部分数据源失败时标记对应区域，保留上次成功的研判', async () => {
    vi.mocked(api.events).mockResolvedValueOnce({ items: [chain(1)] }).mockRejectedValue(new Error('offline'))
    vi.mocked(workflowApi.instances).mockRejectedValue(new Error('workflow unavailable'))
    const wrapper = render()
    await flushPromises()
    expect(wrapper.get('[data-testid="dashboard-updated"]').text()).toContain('UTC+8')
    expect(wrapper.text()).toContain('暂时无法读取工单')
    await wrapper.get('[data-testid="dashboard-refresh"]').trigger('click')
    await flushPromises()
    expect(wrapper.get('[data-testid="dashboard-error"]').text()).toContain('上次读取')
    expect(wrapper.get('.terrain-preview__region').text()).toContain('540121')
    expect(wrapper.get('[data-testid="embedded-monitor"]').text()).toBe('/ 1')
    wrapper.unmount()
  })

  it('首次加载失败时以未核实状态标注风险数量', async () => {
    vi.mocked(api.events).mockRejectedValue(new Error('offline'))
    const wrapper = render()
    await flushPromises()
    expect(wrapper.get('[data-testid="dashboard-terrain"]').text()).toContain('风险区域 —')
    expect(wrapper.get('[data-testid="dashboard-error"]').text()).toContain('风险数量暂未核实')
    wrapper.unmount()
  })

  it('可见时每 15 秒刷新研判，卸载停止轮询', async () => {
    vi.useFakeTimers({ toFake: ['setInterval', 'clearInterval'] })
    const wrapper = render()
    await flushPromises()
    await vi.advanceTimersByTimeAsync(15_000)
    expect(api.events).toHaveBeenCalledTimes(2)
    wrapper.unmount()
    await vi.advanceTimersByTimeAsync(15_000)
    expect(api.events).toHaveBeenCalledTimes(2)
  })
})

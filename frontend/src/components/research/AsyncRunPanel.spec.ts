import { flushPromises, mount } from '@vue/test-utils'
import { afterEach, describe, expect, it, vi } from 'vitest'
import { getHazardRun, getHazardRunReport, type HazardRunStatus } from '@/api/hazardsRuns'
import AsyncRunPanel from './AsyncRunPanel.vue'

vi.mock('@/api/hazardsRuns', () => ({
  getHazardRun: vi.fn(), getHazardRunReport: vi.fn(), RUN_STATUS_LABELS: { completed: '已完成' },
}))
const done = { status: 'completed', report_available: true } as HazardRunStatus

describe('后台研究任务', () => {
  afterEach(() => { vi.useRealTimers(); vi.resetAllMocks() })
  it('报告加载失败可以重试，成功后停止轮询', async () => {
    vi.useFakeTimers()
    vi.mocked(getHazardRun).mockImplementation(async run_id => ({ ...done, run_id }))
    vi.mocked(getHazardRunReport).mockRejectedValueOnce(new Error('连接中断')).mockResolvedValue({ region: '波密' })
    const wrapper = mount(AsyncRunPanel, { props: { runIds: ['run_a'] } })
    await flushPromises()
    expect(wrapper.text()).toContain('连接中断')
    await wrapper.get('button').trigger('click')
    await flushPromises()
    expect(wrapper.emitted('finished')).toEqual([[{ runId: 'run_a', report: { region: '波密' } }]])
    await vi.advanceTimersByTimeAsync(5000)
    expect(getHazardRun).toHaveBeenCalledTimes(2)
    wrapper.unmount()
  })

  it('切换到另一个编号后忽略前一份迟到的报告', async () => {
    let finish!: (report: Record<string, unknown>) => void
    vi.mocked(getHazardRun).mockImplementation(async run_id => ({ ...done, run_id }))
    vi.mocked(getHazardRunReport).mockReturnValueOnce(new Promise(resolve => { finish = resolve })).mockResolvedValue({ id: 'new' })
    const wrapper = mount(AsyncRunPanel, { props: { runIds: ['run_old'] } })
    await flushPromises()
    await wrapper.setProps({ runIds: ['run_new'] })
    await flushPromises()
    finish({ id: 'old' })
    await flushPromises()
    expect(wrapper.emitted('finished')).toEqual([[{ runId: 'run_new', report: { id: 'new' } }]])
    wrapper.unmount()
  })

  it('旧深链不能把跨项目拒绝伪装成正在运行，错配的任务也不取报告', async () => {
    for (const failure of [403, 404, 0]) {
      if (failure) vi.mocked(getHazardRun).mockRejectedValueOnce({ status: failure })
      else vi.mocked(getHazardRun).mockResolvedValueOnce({ ...done, run_id: 'run_other' })
      const wrapper = mount(AsyncRunPanel, { props: { runIds: ['run_old'] } })
      await flushPromises()
      expect(wrapper.text()).toContain(failure ? '不在当前可访问范围' : '任务编号不匹配')
      expect(wrapper.text()).not.toContain('正在等待')
      expect(getHazardRunReport).not.toHaveBeenCalled()
      wrapper.unmount()
    }
  })
})

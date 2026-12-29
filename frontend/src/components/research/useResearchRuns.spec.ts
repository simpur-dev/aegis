import { mount } from '@vue/test-utils'
import { defineComponent, h } from 'vue'
import { afterEach, describe, expect, it, vi } from 'vitest'

import * as api from '@/api/hazards'
import * as jobs from '@/api/hazardsRuns'
import { prepareResearchRequest, useResearchRuns } from './useResearchRuns'

describe('灾种研究提交与报告', () => {
  afterEach(() => { vi.restoreAllMocks() })

  it('多选框显式选择一个灾种时，同步与异步不再走不同的灾种', () => {
    const draft = { ...api.emptyHazardDraft(), hazard_type: 'debris_flow', region: '  波密县  ' }
    expect(prepareResearchRequest(draft, ['rockfall'], false, false)).toMatchObject({
      kind: 'single', body: { hazard_type: 'rockfall', region: '波密县' },
    })
    expect(prepareResearchRequest(draft, ['rockfall'], false, true)).toMatchObject({
      kind: 'background', body: { hazard_types: ['rockfall'], region: '波密县' },
    })
    expect(prepareResearchRequest(draft, [], false, false)).toMatchObject({
      kind: 'single', body: { hazard_type: 'debris_flow' },
    })
  })

  it('自动识别不夹带旧灾种，空白研究内容与越界超时不能提交', () => {
    const draft = api.emptyHazardDraft()
    const selected = ['landslide', 'rockfall']
    expect(prepareResearchRequest(draft, selected, true, true).kind).toBe('invalid')
    draft.user_request = '研判泥石流'
    expect(prepareResearchRequest(draft, selected, true, false)).toMatchObject({ kind: 'multi', body: { hazard_types: [] } })
    expect(prepareResearchRequest(draft, selected, false, false)).toMatchObject({ kind: 'multi', body: { hazard_types: selected } })
    draft.timeout_ms = -1
    expect(prepareResearchRequest(draft, selected, false, true).kind).toBe('invalid')
  })

  it('切换到其他运行后，忽略旧同步报告与过期轮询的成败回执', async () => {
    const consumed = vi.fn()
    let deliver!: (result: api.HazardWorkflowReport) => void
    vi.spyOn(api, 'runHazardWorkflow').mockReturnValue(new Promise(resolve => { deliver = resolve }))
    vi.spyOn(jobs, 'listHazardRuns').mockResolvedValue({ runs: [] })
    let runs!: ReturnType<typeof useResearchRuns>
    const wrapper = mount(defineComponent({
      setup() {
        runs = useResearchRuns(consumed)
        return () => h('div')
      },
    }))
    const pending = runs.run()
    runs.selectRuns(['run_current'])
    deliver(api.normalizeHazardResult({ hazard_type: 'debris_flow' }))
    await pending
    runs.onRunFinished({ runId: 'run_old', report: {} })
    runs.onRunFailed({ runId: 'run_old', error: '旧任务' })
    expect(consumed).not.toHaveBeenCalled()
    expect(runs.report.value).toBeNull()
    expect(runs.failure.value).toBeNull()
    expect(runs.activeReports.value).toEqual([])
    runs.onRunFinished({ runId: 'run_current', report: {
      hazard_type: 'landslide', warning_result: { review_id: 'review_current' },
    } })
    expect(runs.activeReports.value[0].hazard_type).toBe('landslide')
    expect(runs.reviewLinks.value.map(link => link.id)).toEqual(['review_current'])
    wrapper.unmount()
  })
})

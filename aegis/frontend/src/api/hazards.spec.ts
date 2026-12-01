import { describe, expect, it } from 'vitest'

import {
  HAZARD_DEFAULTS,
  HAZARD_LIMITS,
  emptyHazardDraft,
  preflightHazardWorkflow,
  requireHazardWorkflowReport,
  toHazardWorkflowBody,
  type HazardWorkflowBody,
  type HazardWorkflowReport,
} from './hazards'

function body(overrides: Partial<HazardWorkflowBody> = {}): HazardWorkflowBody {
  return { ...HAZARD_DEFAULTS, ...overrides }
}

function validReport(): HazardWorkflowReport {
  return {
    event_id: 'EVT-1',
    hazard_type: 'debris_flow',
    region: '',
    task_status: 'completed',
    agent_status: { data_agent: 'success' },
    human_review_required: false,
    final_report: {
      event_id: 'EVT-1',
      hazard_type: 'debris_flow',
      task_type: 'full_analysis',
      region: '',
      analysis_time: '',
      task_status: 'completed',
      finished_at: '2026-11-30T10:00:00Z',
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
        agent_call_log: [{ agent: 'data_agent', attempt: 1, status: 'success', error: null, elapsed_s: 1.2 }],
      },
      error_history: [],
      human_review_required: false,
      feedback_review: { feedback_loop_count: 0, max_feedback_loops: 2, rerun_plan: [], decisions: [], note: '' },
      mock_disclosure: {},
      capability_limits: [],
      summary_text: '',
    },
    error_message: '',
    data_result: {},
    risk_result: {},
    simulation_result: {},
    warning_result: {},
    feedback_result: {},
  }
}

describe('toHazardWorkflowBody', () => {
  it('缺格回落到后端默认值', () => {
    expect(toHazardWorkflowBody(emptyHazardDraft())).toEqual(HAZARD_DEFAULTS)
  })

  it('裁剪超长文本并 trim', () => {
    const draft = emptyHazardDraft()
    draft.region = `  ${'x'.repeat(HAZARD_LIMITS.region.max + 20)}  `
    const result = toHazardWorkflowBody(draft)
    expect(result.region).toBe('x'.repeat(HAZARD_LIMITS.region.max))
  })

  it('非法 task_type 回落到默认 full_analysis', () => {
    const draft = emptyHazardDraft()
    draft.task_type = 'bogus'
    expect(toHazardWorkflowBody(draft).task_type).toBe('full_analysis')
  })
})

describe('preflightHazardWorkflow', () => {
  it('合法请求通过', () => {
    expect(preflightHazardWorkflow(body())).toBe('')
  })

  it('hazard_type 留空被拦', () => {
    expect(preflightHazardWorkflow(body({ hazard_type: '' }))).toContain('必填')
  })

  it('非法 task_type 被拦', () => {
    expect(preflightHazardWorkflow(body({ task_type: 'bogus' as never }))).toContain('受控词表')
  })

  it('event_id 形状不合法被拦', () => {
    expect(preflightHazardWorkflow(body({ event_id: 'abc' }))).toContain('形状不合法')
  })

  it('timeout_ms 越界被拦', () => {
    expect(preflightHazardWorkflow(body({ timeout_ms: 100 }))).toContain('超出后端')
  })
})

describe('requireHazardWorkflowReport', () => {
  it('缺键时抛 502', () => {
    expect(() => requireHazardWorkflowReport({ event_id: 'x' })).toThrow(/缺键/)
  })

  it('final_report 不是对象时抛 502', () => {
    expect(() => requireHazardWorkflowReport({ ...validReport(), final_report: null })).toThrow(/final_report/)
  })

  it('合法报告原样返回', () => {
    const report = validReport()
    expect(requireHazardWorkflowReport(report)).toEqual(report)
  })

  it('缺少五份交付物时降级为 {}，不整页拒绝', () => {
    const report = validReport() as Partial<HazardWorkflowReport>
    delete report.data_result
    delete report.risk_result
    delete report.simulation_result
    delete report.warning_result
    delete report.feedback_result
    const result = requireHazardWorkflowReport(report)
    expect(result.data_result).toEqual({})
    expect(result.risk_result).toEqual({})
    expect(result.simulation_result).toEqual({})
    expect(result.warning_result).toEqual({})
    expect(result.feedback_result).toEqual({})
  })

  it('接受 mock 替身出口（execution_plan 在顶层、final_report 只有 summary/mock_only）', () => {
    // 后端 agents/mock.py:_hazard_workflow 的真实返回形状。
    const mock = {
      event_id: '',
      hazard_type: 'debris_flow',
      region: '西藏波密',
      task_status: 'completed',
      agent_status: {
        data_agent: 'provided',
        risk_agent: 'provided',
        simulation_agent: 'skipped',
        warning_agent: 'provided',
        feedback_agent: 'provided',
      },
      execution_plan: ['data_agent', 'risk_agent', 'simulation_agent', 'warning_agent', 'feedback_agent'],
      final_report: { summary: 'mock 闭环报告', mock_only: true },
      error_history: [],
    }
    const result = requireHazardWorkflowReport(mock)
    expect(result.final_report.mock_only).toBe(true)
    expect(result.execution_plan).toHaveLength(5)
    expect(result.data_result).toEqual({})
    expect(result.risk_result).toEqual({})
  })
})

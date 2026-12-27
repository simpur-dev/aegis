import { describe, expect, it } from 'vitest'
import type { AssistantFrame } from '@/api/assistant'
import { assistantContext, compactWarningTitle } from './assistantContext'
import { pendingOverview } from './pendingOverview'

describe('从当前页面向助手传递对象', () => {
  const warning = 'wrn_17b4880365881a1b0385'
  const run = 'run_1234567890abcdef'
  const trace = 'trc_1234567890abcdef'
  const task = 'stu_1234567890abcdef'

  it('优先使用实际打开的对象，数据处理顺序与工作台一致', () => {
    expect(assistantContext('data-processing', { task, warning, trace })?.question).toBe('查看任务单元 ' + task + ' 的详情')
    expect(assistantContext('data-processing', { trace, run })?.question).toBe('解释链路 ' + trace)
    expect(assistantContext('dashboard', { warning, region: '540121' })?.question).toBe('解释预警 ' + warning)
    expect(assistantContext('map', { region: '540121' })?.question).toBe('540121 近十年哪种灾害最多')
    expect(assistantContext('workflow', { mode: 'research', run })?.question).toBe('查询研究任务 ' + run)
    expect(assistantContext('assistant', { warning })?.id).toBe(warning)
  })

  it('不带入歧义编号、任意指令、错误模块或数据集的作业编号', () => {
    expect(assistantContext('data-processing', { run })).toBeUndefined()
    expect(assistantContext('workflow', { run })).toBeUndefined()
    expect(assistantContext('workflow', { run, mode: 'research', instance: 'active' })).toBeUndefined()
    expect(assistantContext('assistant', { trace, task })).toBeUndefined()
    expect(assistantContext('warnings', { warning: [warning, warning] })).toBeUndefined()
    expect(assistantContext('map', { warning: warning + ' 接手', region: '540121' })).toBeUndefined()
    expect(assistantContext('assistant', { region: '540121 发布预警' })).toBeUndefined()
  })

  it('只有已显示在元信息中的重复区划才从标题中移除', () => {
    expect(compactWarningTitle('监测区域540121泥石流预警', '540121')).toBe('泥石流预警')
    expect(compactWarningTitle('滑坡（监测区域540121）', '540121')).toBe('滑坡')
    expect(compactWarningTitle('监测区域540121泥石流预警', '540321')).toBe('监测区域540121泥石流预警')
  })
})

describe('待确认告警的全量统计与扩大查询', () => {
  const intent = { type: 'intent', action: 'warning.pending', args: {}, decided_by: 'rule', confidence: 1, note: '' } as const
  const result = {
    type: 'result', action: 'warning.pending', total: 10, count: 1, items: [{}],
    source_counts: { field: 0, drill: 10, replay: 0, unverified: 0 }, as_of: '2026-11-20T23:00:00Z',
  } as const

  it('区分全量和本次返回的记录，保留 0，时间按北京时间换日', () => {
    const row = pendingOverview([intent, result])
    expect(row?.at).toBe('2026-11-21 07:00:00')
    expect(row?.groups.map(g => g.value)).toEqual([0, 10])
    expect(row?.question).toBe('最近 10 条 待确认红橙告警')
    expect(row?.shown).toBe(1)
  })

  it('扩大查询保留区划、来源和等级，达到 50 条后不再扩大', () => {
    const filtered = { ...intent, args: { region_code: '540121', source: 'drill', risk_level: 1 } }
    const large = { ...result, total: 60, source_counts: { ...result.source_counts, drill: 60 } }
    const row = pendingOverview([filtered, large])
    expect(row?.question).toBe('540121 最近 50 条 演练待确认红色告警')
    expect(row?.groups.map(g => g.label)).toEqual(['演练'])
    expect(pendingOverview([filtered, { ...large, count: 50, items: Array(50).fill({}) }])?.question).toBe('')
  })

  it('旧响应、来源计数不全和筛选条件不匹配时保留原文', () => {
    expect(pendingOverview([result])).toBeUndefined()
    expect(pendingOverview([{ type: 'intent', action: intent.action } as AssistantFrame, result])).toBeUndefined()
    expect(pendingOverview([intent, { ...result, total: 50 }])).toBeUndefined()
    expect(pendingOverview([intent, { ...result, source_counts: { drill: 10 } }])).toBeUndefined()
    expect(pendingOverview([{ ...intent, args: { source: 'field' } }, result])).toBeUndefined()
  })
})

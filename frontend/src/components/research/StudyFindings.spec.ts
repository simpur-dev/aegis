import { mount } from '@vue/test-utils'
import { expect, it } from 'vitest'
import { emptyHazardDraft, type StudySummary } from '@/api/hazards'
import { prepareResearchRequest } from './useResearchRuns'
import StudyFindings from './StudyFindings.vue'
import ResearchTopology from './ResearchTopology.vue'

it('专题在同步、后台和多灾种保持同一目标，缺少区域时拦截', () => {
  const draft = { ...emptyHazardDraft(), study_kind: 'reconstruction' as const, analysis_time: '2026-08-26' }
  expect(prepareResearchRequest(draft, [], false, true).kind).toBe('invalid')
  draft.region = '吉隆县'
  for (const background of [true, false]) {
    for (const selected of [[], ['debris_flow', 'landslide']]) {
      expect(prepareResearchRequest(draft, selected, false, background)).toMatchObject({
        body: { study_kind: 'reconstruction', analysis_time: draft.analysis_time, region: draft.region },
      })
    }
  }
})

it('现场定级和预警不出现在离线智能体拓扑中', () => {
  const view = mount(ResearchTopology, { props: { offline: true } })
  expect(view.findAll('[role=listitem]')).toHaveLength(3)
  expect(view.text()).toContain('research_agent')
  expect(view.text()).not.toMatch(/risk_agent|warning_agent|simulation_agent/)
})

it('逐小时保留零值和缺测，展示限制、来源与复核结果', async () => {
  const study: StudySummary = {
    kind: 'reconstruction', title: '事件复原', region: '吉隆', hazard: '泥石流', status: 'partial',
    label: '部分完成', summary: '缺少目录事件', findings: [], limitations: ['仅为同期气象背景'],
    metrics: [], timeline: [], sources: [{ file: 'example.json', sha256: 'abc' }], audit: [{ label: '版本', passed: true }],
    rain: { source: 'ERA5', note: '', series: [{ name: '口岸', lon: 85, lat: 28, values: [0, null, 1.5] }] },
  }
  const view = mount(StudyFindings, { props: { study } })
  expect(view.text()).toContain('0 mm')
  await view.get('input').setValue('1')
  expect(view.text()).toContain('缺测')
  await view.get('input').setValue('2')
  expect(view.text()).toContain('1.5 mm')
  expect(view.text()).toContain('仅为同期气象背景')
  expect(view.text()).toContain('example.json')
  expect(view.text()).toContain('复核通过 1/1')
})

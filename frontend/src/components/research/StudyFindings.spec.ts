import { flushPromises, mount } from '@vue/test-utils'
import { expect, it, vi } from 'vitest'
import * as hazards from '@/api/hazards'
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

it('引文按报告版本查页，切换报告时丢弃旧结果，原件未核验时不开放查页', async () => {
  const study: StudySummary = {
    kind: 'history', title: '历史研究', region: '波密县', hazard: '雪崩', status: 'ready',
    label: '已完成', summary: '历史记录', findings: [], limitations: [], metrics: [], timeline: [], sources: [], audit: [],
    version: 'a'.repeat(64), citation_status: 'ready', citation_note: '仅供参考',
    citations: [{
      number: 1, topic: '风运雪', application: '研究提示', excerpt: '摘录测试', title: '测试文献',
      locator: 'PDF 第 5 页', section: '2.1 影响因素', publication: '2026', page: 5, doi: '10.1/example',
      sha256: 'b'.repeat(64), excerpt_sha256: 'c'.repeat(64), extraction: '文本层', file: 'a.pdf', scope: 'reference_only',
    }],
  }
  const search = vi.spyOn(hazards, 'findLiteraturePages').mockResolvedValue({
    hits: [{ title: '另一个匹配页', page: 3, locator: 'PDF 第 3 页', matches: 2, topics: ['雪层结构'] }], version: study.version!,
  })
  const view = mount(StudyFindings, { props: { study } })
  try {
    const box = view.get('[data-testid="study-literature"]')
    expect(box.get('blockquote').text()).toContain('摘录测试')
    expect(box.text()).toContain('PDF 第 5 页 · 2.1 影响因素')
    expect(box.get('a').attributes('href')).toBe('https://doi.org/10.1/example')
    await box.get('button').trigger('click')
    await box.get('input').setValue('风运雪')
    await box.get('form').trigger('submit')
    await flushPromises()
    expect(search).toHaveBeenCalledWith('风运雪', study.version, expect.any(AbortSignal))
    expect(box.text()).toContain('PDF 第 3 页 · 2 处')
    expect(box.text()).toContain('已核对摘录 · 雪层结构')
    await view.setProps({ study: { ...study, citations: [], citation_status: 'invalid', citation_note: '校验失败' } })
    expect(box.text()).toContain('校验失败')
    expect(box.text()).not.toMatch(/另一个匹配页|摘录测试/)
    expect(box.find('button').exists()).toBe(false)
  } finally {
    search.mockRestore()
    view.unmount()
  }
})

import { mount, RouterLinkStub } from '@vue/test-utils'
import { describe, expect, it } from 'vitest'
import ResearchReceipt from './ResearchReceipt.vue'

const row = {
  run_id: 'run_1111111122222222', region: '西藏波密', hazard_label: '泥石流', status_label: '已完成',
  reviews: [{ review_id: 'rev_2222222233333333', status: 'reviewed', label: '防范建议' }],
}
const global = { stubs: { RouterLink: RouterLinkStub } }
describe('助手与研究任务', () => {
  it('按编号关联版本和批次，零值保留，差异不推断原因', () => {
    const batch = 'register_' + 'a'.repeat(32)
    const version = 'b'.repeat(64)
    const comparison = { state: 'verified', summary: '对比两项输入', stages: [
      { agent: 'data_agent', changed: true, first: 'success', second: 'success', fields: ['processed_data'] },
    ], runs: [{ run_id: row.run_id, version, batches: [batch], quality: { total_input: 2, total_output: 2, duplicates_removed: 0 } }] }
    const wrapper = mount(ResearchReceipt, { props: { rows: [row], comparison }, global })
    expect(wrapper.text()).toContain('去重 0')
    expect(wrapper.text()).toContain('变化字段 · processed_data')
    expect(wrapper.findAllComponents(RouterLinkStub).map(link => link.props('to'))).toContainEqual({
      path: '/data-processing', query: { research_run: row.run_id, research_batch: batch, research_version: version },
    })
  })

  it('显示各次研究的具体出处，转换版与原版页码分开', () => {
    const changes = [{ file: '技术要求.doc', change: '引用段落不同', citations: [
      [{ page: 25, locator: '转换版第 25 页', section: '第二章 4.1', topic: '泥石流调查要素' }],
      [{ page: 14, section: '第二章 2.2', topic: '资料溯源' }],
    ] }]
    const wrapper = mount(ResearchReceipt, {
      props: { rows: [row], comparison: { state: 'verified', changes, change_count: 1 } }, global,
    })
    const sources = wrapper.get('.compare details[open]')
    expect(sources.text()).toContain('技术要求.doc')
    expect(sources.findAll('.compare__citation').map(item => item.text())).toEqual([
      '第一项转换版第 25 页 · 第二章 4.1 · 泥石流调查要素', '第二项第 14 页 · 第二章 2.2 · 资料溯源',
    ])
  })

  it('只给导入的验收任务标明归档来源', () => {
    const wrapper = mount(ResearchReceipt, { props: { rows: [
      { ...row, origin: 'acceptance', created_at: '2026-11-28T23:00:00Z' },
      { ...row, run_id: 'run_4444444455555555', created_at: '2026-11-28T21:00:00Z' },
    ] }, global })
    const links = wrapper.findAll('[data-testid="assistant-research-run"]')
    expect(links[0].text()).toContain('验收归档')
    expect(links[1].text()).not.toContain('验收归档')
  })

  it('只使用任务及审核编号构造站内链接', () => {
    const wrapper = mount(ResearchReceipt, {
      props: { rows: [row, { run_id: 'bad' }] },
      global,
    })
    expect(wrapper.findAllComponents(RouterLinkStub).map(item => item.props('to'))).toEqual([
      { name: 'workflow', query: { mode: 'research', run: row.run_id } },
      { name: 'reviews', query: { review: row.reviews[0]?.review_id } },
    ])
    expect(wrapper.text()).toContain('已审核')
    expect(wrapper.get('[role="alert"]').text()).toContain('缺少有效编号')
  })

  it('逐项显示创建时间、实际流程状态与研判结论，失败记录也保留原次序', () => {
    const wrapper = mount(ResearchReceipt, { props: { rows: [
      { ...row, run_id: 'run_4444444455555555', created_at: '2026-11-28T23:00:00Z', status_label: '执行失败' },
      { ...row, created_at: '2026-11-28T21:00:00Z', outcome: '证据不足，无法判断' },
    ] }, global })
    const links = wrapper.findAll('[data-testid="assistant-research-run"]')
    expect(links.map(link => link.get('time').text())).toEqual(['创建于 2026-11-29 07:00:00', '创建于 2026-11-29 05:00:00'])
    expect(links[0].text()).toContain('执行失败')
    expect(links[1].text()).toContain('已完成')
    expect(links[1].text()).toContain('证据不足，无法判断')
  })
})

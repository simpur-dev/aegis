import { mount, RouterLinkStub } from '@vue/test-utils'
import { describe, expect, it } from 'vitest'
import ResearchReceipt from './ResearchReceipt.vue'

const row = {
  run_id: 'run_1111111122222222', region: '西藏波密', hazard_label: '泥石流', status_label: '已完成',
  reviews: [{ review_id: 'rev_2222222233333333', status: 'reviewed', label: '防范建议' }],
}
const global = { stubs: { RouterLink: RouterLinkStub } }
describe('助手与研究任务', () => {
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

import { mount, RouterLinkStub } from '@vue/test-utils'
import { describe, expect, it } from 'vitest'
import type { AssistantFrame } from '@/api/assistant'
import ResearchReceipt from './ResearchReceipt.vue'

const row = {
  run_id: 'run_1111111122222222', region: '西藏波密', hazard_label: '泥石流', status_label: '已完成',
  reviews: [{ review_id: 'rev_2222222233333333', status: 'reviewed', label: '防范建议' }],
}
const global = { stubs: { RouterLink: RouterLinkStub } }
describe('助手与研究任务', () => {
  it('只使用任务及审核编号构造站内链接', () => {
    const wrapper = mount(ResearchReceipt, {
      props: { frames: [{ type: 'result', action: 'research.query', research_runs: [row, { run_id: 'bad' }] }], decisions: {} },
      global,
    })
    expect(wrapper.findAllComponents(RouterLinkStub).map(item => item.props('to'))).toEqual([
      { name: 'workflow', query: { mode: 'research', run: row.run_id } },
      { name: 'reviews', query: { review: row.reviews[0]?.review_id } },
    ])
    expect(wrapper.text()).toContain('已审核')
  })

  it('提案确认成功后才出现后台任务入口', async () => {
    const frames = [{ type: 'proposal', action: 'research.start', action_id: 'act_123' }] as AssistantFrame[]
    const wrapper = mount(ResearchReceipt, { props: { frames, decisions: {} }, global })
    expect(wrapper.find('a').exists()).toBe(false)
    await wrapper.setProps({ decisions: { act_123: { kind: 'result', result: { status: 'executed', result: { research_runs: [row] } } } } })
    expect(wrapper.get('[data-testid="assistant-research-run"]').text()).toContain(row.run_id)
  })
})

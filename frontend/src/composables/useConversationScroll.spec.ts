import { mount } from '@vue/test-utils'
import { defineComponent, h, nextTick, ref } from 'vue'
import { describe, expect, it } from 'vitest'
import { useConversationScroll } from './useConversationScroll'

function openConversation() {
  const state = {
    frames: ref([1]), streaming: ref(false), pendingText: ref(''),
    dockPane: ref<string | null>(null), showShortcuts: ref(false), compact: ref(false),
  }
  let position!: ReturnType<typeof useConversationScroll>
  const wrapper = mount(defineComponent({
    setup() {
      position = useConversationScroll(state)
      return () => h('div', { ref: position.scrollHost, class: 'chat__scroll', onScroll: position.updateScrollPosition }, [
        h('div', { class: 'dialogue' }, h('div', { class: 'turn' }, [
          h('button', { onClick: position.revealRows }),
          h('div', { class: 'result__rows' }),
          h('div', { class: 'proposal' }, [
            h('button', { class: 'confirm' }),
            h('div', { class: 'research-receipt' }, h('div', { class: 'run' })),
          ]),
        ])),
      ])
    },
  }))
  const host = wrapper.element as HTMLElement
  Object.defineProperties(host, { scrollHeight: { value: 1200 }, clientHeight: { value: 400 } })
  const rect = (y: number) => () => new DOMRect(0, y - host.scrollTop, 350, 100)
  wrapper.get('.turn').element.getBoundingClientRect = rect(600)
  wrapper.get('.result__rows').element.getBoundingClientRect = rect(800)
  host.getBoundingClientRect = () => new DOMRect(0, 0, 350, 400)
  return { wrapper, host, state, position }
}

describe('会话内容定位', () => {
  it.each([[940, 652], [520, 508], [650, 588]])('科研确认定位到完整回执，已在视口内时不移动（%i）', async (y, expected) => {
    const { wrapper, host, position } = openConversation()
    await nextTick()
    const button = wrapper.get('.confirm').element
    wrapper.get('.run').element.getBoundingClientRect = () => new DOMRect(0, y - host.scrollTop, 300, 100)
    await position.withReceiptReveal(button, async () => {})
    expect(host.scrollTop).toBe(expected)
    wrapper.unmount()
  })

  it.each(['wheel', 'touchmove', 'keydown', 'pointerdown'])('等待科研确认时用户已操作 %s，回执不夺走阅读位置', async (interaction) => {
    const { wrapper, host, position } = openConversation()
    await nextTick()
    const button = wrapper.get('.confirm').element
    wrapper.get('.run').element.getBoundingClientRect = () => new DOMRect(0, 750 - host.scrollTop, 300, 100)
    await position.withReceiptReveal(button, async () => {
      await wrapper.trigger(interaction)
      host.scrollTop = 60
      await wrapper.trigger('scroll')
    })
    expect(host.scrollTop).toBe(60)
    wrapper.unmount()
  })

  it('长回复停在本轮开头，明细跳转只移动对话内层', async () => {
    const { wrapper, host, position } = openConversation()
    await nextTick()
    expect(host.scrollTop).toBe(588)
    await wrapper.get('button').trigger('click')
    expect(host.scrollTop).toBe(788)
    position.jumpToLatest()
    expect(host.scrollTop).toBeGreaterThanOrEqual(host.scrollHeight - host.clientHeight)
    expect(position.followsLatest.value).toBe(true)
    wrapper.unmount()
  })

  it('回读历史时，新消息、值班侧栏与快捷入口不会抢走阅读位置', async () => {
    const { wrapper, state, host, position } = openConversation()
    await nextTick()
    host.scrollTop = 120
    await wrapper.trigger('scroll')
    expect(position.followsLatest.value).toBe(false)
    state.frames.value.push(2)
    await nextTick()
    expect(host.scrollTop).toBe(120)
    state.dockPane.value = 'alerts'
    await nextTick()
    host.scrollTop = 0
    await wrapper.trigger('scroll')
    state.dockPane.value = null
    state.showShortcuts.value = true
    await nextTick()
    expect(host.scrollTop).toBe(0)
    state.showShortcuts.value = false
    await nextTick()
    expect(host.scrollTop).toBe(120)
    wrapper.unmount()
  })
})

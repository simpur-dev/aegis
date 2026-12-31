import { nextTick, onMounted, ref, watch, type Ref } from 'vue'
import { revealInChat } from './useConversationModel'

interface ConversationScrollState {
  frames: Readonly<Ref<readonly unknown[]>>
  streaming: Readonly<Ref<boolean>>
  pendingText: Readonly<Ref<string>>
  dockPane: Readonly<Ref<string | null>>
  showShortcuts: Readonly<Ref<boolean>>
  compact: Readonly<Ref<boolean>>
}

/** 滚动位置属于当前容器；页面和抽屉可以共用消息，但不能互相覆盖阅读位置。 */
export function useConversationScroll(state: ConversationScrollState) {
  const { frames, streaming, pendingText, dockPane, showShortcuts, compact } = state
  const scrollHost = ref<HTMLElement | null>(null)
  const followsLatest = ref(true)
  let anchoredAtStart = false
  let savedScroll = 0
  function lastTurn(el: HTMLElement): HTMLElement | undefined {
    const rows = el.querySelectorAll<HTMLElement>('.dialogue > .turn')
    return rows[rows.length - 1]
  }
  function readingAnchor(turn: HTMLElement, host: HTMLElement) {
    // A long question can consume an entire mobile viewport. Keep room for the
    // first actual reply, even while later results are still streaming in.
    const answer = turn.querySelector<HTMLElement>('.turn__assistant')
    if (!answer || !compact.value || !answer.querySelector('.frame, .result, .proposal')) return turn
    const questionHeight = answer.getBoundingClientRect().top - turn.getBoundingClientRect().top
    return questionHeight + 140 > host.clientHeight ? answer : turn
  }
  function updateScrollPosition(): void {
    const el = scrollHost.value
    if (!el || showShortcuts.value || dockPane.value || !frames.value.length) return
    savedScroll = el.scrollTop
    followsLatest.value = el.scrollHeight - el.scrollTop - el.clientHeight < 56
    const last = lastTurn(el)
    anchoredAtStart = !!last && Math.abs(readingAnchor(last, el).getBoundingClientRect().top - el.getBoundingClientRect().top - 12) < 8
  }
  function revealRows(event: Event): void {
    const turn = (event.currentTarget as HTMLElement).closest('.turn')
    revealInChat(turn?.querySelector<HTMLElement>('.result__rows') ?? null, true)
  }
  function jumpToLatest(): void {
    const el = scrollHost.value
    followsLatest.value = true
    if (el) el.scrollTop = el.scrollHeight
  }
  // 确认更新的是原提案而非新消息。只定位发起操作的面板及对应回执。
  async function withReceiptReveal(target: EventTarget | null, submit: () => Promise<void>): Promise<void> {
    const el = scrollHost.value
    const card = target instanceof Element ? target.closest('.proposal') : null
    if (!el || !card || !el.contains(card)) return submit()
    const interaction = new AbortController()
    const cancel = () => interaction.abort()
    for (const type of ['wheel', 'touchmove', 'keydown', 'pointerdown']) {
      el.addEventListener(type, cancel, { passive: true, signal: interaction.signal })
    }
    try {
      await submit()
      await nextTick()
      if (interaction.signal.aborted || dockPane.value || showShortcuts.value || !el.contains(card)) return
      const receipt = card.querySelector<HTMLElement>('.research-receipt .run')
      if (!receipt) return
      const box = receipt.getBoundingClientRect()
      const viewport = el.getBoundingClientRect()
      const top = box.top - viewport.top - 12
      const bottom = box.bottom - viewport.bottom + 12
      // 小屏上提案收起后，回执也可能移动到可见区的上方。
      if (top < 0) el.scrollTop += top
      else if (bottom > 0) el.scrollTop += Math.min(top, bottom)
    } finally {
      interaction.abort()
    }
  }
  /** 长回复对齐本轮开头，避免数据卡片挤走用户的问题和结论。手动「回到最新」仍可直达末尾。 */
  function revealTurn(): void {
    const el = scrollHost.value
    if (!el || showShortcuts.value || dockPane.value) return
    const latest = lastTurn(el)
    if (!latest) return
    const top = el.scrollTop + readingAnchor(latest, el).getBoundingClientRect().top - el.getBoundingClientRect().top - 12
    el.scrollTop = Math.min(el.scrollHeight - el.clientHeight, Math.max(0, top))
    anchoredAtStart = true
  }
  // 等首屏布局的高度约束生效后再定位，否则刷新时会把整段历史当作一屏。
  onMounted(() => { void nextTick(revealTurn) })
  watch([() => frames.value.length, streaming, pendingText, dockPane, showShortcuts, compact], () => {
    if (followsLatest.value || anchoredAtStart) revealTurn()
    else if (scrollHost.value && !dockPane.value && !showShortcuts.value) scrollHost.value.scrollTop = savedScroll
  }, { flush: 'post' })

  return { scrollHost, followsLatest, updateScrollPosition, revealRows, jumpToLatest, withReceiptReveal }
}

import { nextTick } from 'vue'
import { afterEach, describe, expect, it, vi } from 'vitest'

import { assistantApi, setAssistantKey, type ActionRecordDto, type AssistantFrame, type ProposalFrame } from '@/api/assistant'
import { clearOperatorSeat, setOperatorSeat } from '@/api/operatorSeat'
import { clearServiceToken, setServiceToken } from '@/api/serviceToken'
import { reloadAssistantSession, resetAssistantSession, useAssistantSession } from './useAssistantSession'
import { useConversationModel } from './useConversationModel'

const storageKey = 'aegis.assistant.session.v1'
const meta: AssistantFrame = { type: 'meta', session_id: 'as_test', actions: [], llm_configured: false, stream_version: 1 }
const done: AssistantFrame = { type: 'done', session_id: meta.session_id, latency_ms: 20, rejected_count: 0 }
const answer: AssistantFrame = { type: 'answer', text: '上游，0 毫米。' }
const proposal: ProposalFrame = {
  type: 'proposal', session_id: meta.session_id, action: 'report.submit', action_id: 'act_123abc',
  status: 'proposed', expires_in_seconds: 5, summary: '提交上报', args: {},
}
const id = proposal.action_id
function ledger(status: ActionRecordDto['status']): ActionRecordDto {
  return {
    action_id: id, status, action: proposal.action, operator_id: 'duty01',
    expires_at: new Date(Date.now() + 2000).toISOString(), created_at: null, updated_at: null,
    resolved_args: {}, impact_scope: {}, result: null, error: null,
  }
}
async function* stream(...frames: AssistantFrame[]) {
  yield* frames
}

afterEach(() => {
  clearOperatorSeat()
  clearServiceToken()
  resetAssistantSession()
  vi.restoreAllMocks()
  vi.useRealTimers()
})

describe('助手对话与重试', () => {
  it('按轮次和序号去重，忽略其他轮次与结束后的帧', async () => {
    const session = useAssistantSession()
    const item: AssistantFrame = { type: 'result', action: 'chain.list', step_index: 2, step_count: 2,
      turn_id: 'a', seq: 2, step_id: 'a:2', items: [] }
    vi.spyOn(assistantApi, 'chat').mockReturnValueOnce(stream({ ...meta, turn_id: 'a', seq: 1 },
      item, item, { ...item, turn_id: 'b', seq: 3, step_id: 'b:2' },
      { ...answer, turn_id: 'a', seq: 3 }, { ...done, turn_id: 'a', seq: 4 }, { ...item, seq: 5 }))
    session.draft.value = '查询最近两条预警，并查询最近四条链路'
    await session.send()
    expect(session.frames.value.map(f => f.seq)).toEqual([1, 2, 3, 4])
  })

  it('检测传输缺帧，不把不完整答案当成已完成', async () => {
    const session = useAssistantSession()
    vi.spyOn(assistantApi, 'chat').mockReturnValueOnce(stream({ ...meta, turn_id: 'a', seq: 1 },
      { ...answer, turn_id: 'a', seq: 3 }, { ...done, turn_id: 'a', seq: 4 }))
    session.draft.value = '查询任务'
    await session.send()
    expect(session.streamError.value).toContain('步骤不完整')
    expect(session.frames.value).toHaveLength(1)
  })

  it('刷新接回对应预警，清空对话或交接席位时不恢复旧任务', async () => {
    const session = useAssistantSession()
    vi.spyOn(assistantApi, 'chat').mockReturnValueOnce(stream(meta, answer, done))
    session.draft.value = '解释第二条'
    await session.send()
    session.handlingWarning.value = 'wrn_abc123'
    await nextTick()
    reloadAssistantSession()
    expect(session.handlingWarning.value).toBe('wrn_abc123')
    session.clearTimeline()
    expect(session.handlingWarning.value).toBe('')
    session.handlingWarning.value = 'wrn_other'
    setOperatorSeat('duty01')
    expect(session.handlingWarning.value).toBe('')
  })

  it('页面、抽屉共用请求，停止后立即可发下一句，迟到的旧帧不能覆盖新会话', async () => {
    const page = useAssistantSession()
    const drawer = useAssistantSession()
    let release!: () => void
    const wait = new Promise<void>((resolve) => { release = resolve })
    const chat = vi.spyOn(assistantApi, 'chat').mockReturnValueOnce((async function* () {
      await wait
      yield { ...meta, session_id: 'as_previous' }
    })()).mockReturnValueOnce(stream(meta, answer, done))
    page.draft.value = '旧问题'
    const previous = page.send()
    await drawer.send()
    expect(drawer.draft.value).toBe('')
    expect(drawer.pendingText.value).toBe('旧问题')
    expect(chat).toHaveBeenCalledTimes(1)
    drawer.stopStream()
    expect(page.streaming.value).toBe(false)
    expect(page.draft.value).toBe('旧问题')
    expect(chat.mock.calls[0][1]?.signal?.aborted).toBe(true)
    page.draft.value = '新问题'
    await page.send()
    release()
    await previous
    expect(drawer.frames.value).toEqual([meta, answer, done])
    expect(drawer.sentTexts.value).toEqual(['新问题'])
    expect(drawer.streamError.value).toBe('')
  })

  it('流中断时不覆盖已开始编辑的下一条问题', async () => {
    const session = useAssistantSession()
    vi.spyOn(assistantApi, 'chat').mockReturnValueOnce(stream(meta))
    session.draft.value = '原问题'
    const response = session.send()
    session.draft.value = '下一条'
    await response
    expect(session.draft.value).toBe('下一条')
    expect(session.streamError.value).toContain('回复中断')
    expect(session.recoverableQuestion.value).toBe('原问题')
    session.regionCode.value = '540121'
    expect(session.recoverableQuestion.value).toBe('')
    session.regionCode.value = ''
    session.reporter.value = '接班人'
    expect(session.recoverableQuestion.value).toBe('')
  })

  it('连续点击和同一流重传元信息、同号提案，仍只有一个问题和一张确认卡', async () => {
    const session = useAssistantSession()
    const chat = vi.spyOn(assistantApi, 'chat').mockReturnValueOnce(stream(meta, answer, done))
      .mockReturnValueOnce(stream(meta, { ...meta }, proposal, { ...proposal }, done))
    session.draft.value = '看雨量'
    await session.send()
    session.draft.value = '提交上报'
    await Promise.all(Array.from({ length: 50 }, () => session.send()))
    expect(chat).toHaveBeenCalledTimes(2)
    const { turns } = useConversationModel(session.frames, session.sentTexts)
    expect(turns.value.map(turn => turn.userText)).toEqual(['看雨量', '提交上报'])
    expect(turns.value[1].frames.filter(frame => frame.type === 'proposal')).toHaveLength(1)
  })

  it('上一轮已有回答时，缺少开头 meta 的回复不能挤占旧问题，重试仍用原提交键', async () => {
    const session = useAssistantSession()
    const chat = vi.spyOn(assistantApi, 'chat')
      .mockReturnValueOnce(stream(meta, answer, done))
      .mockReturnValueOnce(stream({ type: 'answer', text: '缺少会话号' }, done))
      .mockReturnValueOnce(stream(meta, answer, done))
    session.draft.value = '看雨量'
    await session.send()
    session.handlingWarning.value = 'wrn_abc123'
    session.draft.value = '继续查询'
    await session.send()
    expect(session.frames.value).toEqual([meta, answer, done])
    expect(session.sentTexts.value).toEqual(['看雨量'])
    expect(session.draft.value).toBe('继续查询')
    await session.send()
    expect(chat.mock.calls[2][0].idempotency_key).toBe(chat.mock.calls[1][0].idempotency_key)
    expect(session.handlingWarning.value).toBe('wrn_abc123')
  })

  it('同一请求里切换到其他会话不接收其回答和提案，明确标记重置的新一轮正常恢复', async () => {
    const session = useAssistantSession()
    const otherMeta = { ...meta, session_id: 'as_else' }
    const otherDone = { ...done, session_id: otherMeta.session_id }
    vi.spyOn(assistantApi, 'chat')
      .mockReturnValueOnce(stream(meta, otherMeta, { ...proposal, session_id: otherMeta.session_id }, otherDone))
      .mockReturnValueOnce(stream({ ...otherMeta, context_reset: true }, answer, otherDone))
    session.draft.value = '查询雨量'
    await session.send()
    expect(session.sessionId.value).toBe(meta.session_id)
    expect(session.frames.value).toEqual([meta])
    expect(session.draft.value).toBe('查询雨量')
    await session.send()
    expect(session.sessionId.value).toBe(otherMeta.session_id)
    expect(session.frames.value).toEqual([{ ...otherMeta, context_reset: true }, answer, otherDone])
    expect(session.draft.value).toBe('')
  })

  it('回包点名的操作席位与当前选择不一致时，不渲染、不保存、不更新会话号', async () => {
    setOperatorSeat('duty01')
    const session = useAssistantSession()
    vi.spyOn(assistantApi, 'chat').mockReturnValueOnce(stream(
      { ...meta, operator_id: 'lead02' }, { type: 'answer', text: '其他席位的内容' }, done,
    ))
    session.draft.value = '查询雨量'
    await session.send()
    await nextTick()
    expect(session.frames.value).toEqual([])
    expect(session.sessionId.value).toBeNull()
    expect(sessionStorage.getItem(storageKey)).not.toContain('其他席位的内容')
    expect(session.streamError.value).toContain('席位')
    expect(session.draft.value).toBe('查询雨量')
  })

  it('断流后整页刷新能接回草稿和原提交键，重试完成后只渲染一轮', async () => {
    const session = useAssistantSession()
    const chat = vi.spyOn(assistantApi, 'chat')
      .mockReturnValueOnce(stream(meta, { type: 'status', text: '处理中' }))
      .mockReturnValueOnce(stream(meta, answer, done)).mockReturnValueOnce(stream(meta, answer, done))
    session.draft.value = '吉隆雨量'
    session.regionCode.value = '540234'
    await session.send()
    await nextTick()
    reloadAssistantSession()
    expect(session.draft.value).toBe('吉隆雨量')
    expect(session.regionCode.value).toBe('540234')
    await session.send()
    expect(chat.mock.calls[1][0].idempotency_key).toBe(chat.mock.calls[0][0].idempotency_key)
    expect(useConversationModel(session.frames, session.sentTexts).turns.value).toEqual([
      { userText: '吉隆雨量', frames: [meta, answer, done] },
    ])
    session.draft.value = '吉隆雨量'
    await session.send()
    expect(chat.mock.calls[2][0].idempotency_key).not.toBe(chat.mock.calls[0][0].idempotency_key)
  })

  it('错误帧或会话号不符的 done 都不能清空问题或丢掉重试键', async () => {
    const session = useAssistantSession()
    const chat = vi.spyOn(assistantApi, 'chat')
      .mockReturnValueOnce(stream(meta, { type: 'error', code: 'E_ASSISTANT_BUSY', message: '稍后重试' }, done))
      .mockReturnValueOnce(stream(meta, { ...done, session_id: 'as_other' }))
      .mockReturnValueOnce(stream(meta, answer, done))
    session.draft.value = '查雨量'
    await session.send()
    expect(session.draft.value).toBe('查雨量')
    await session.send()
    expect(session.streamError.value).toContain('回复中断')
    expect(session.draft.value).toBe('查雨量')
    await session.send()
    expect(new Set(chat.mock.calls.map(([req]) => req.idempotency_key)).size).toBe(1)
    expect(session.sentTexts.value).toEqual(['查雨量'])
    expect(session.draft.value).toBe('')
  })

  it('重试首帧只有服务错误时，保留断线前已返回的结果及其原问题', async () => {
    const session = useAssistantSession()
    const partial: AssistantFrame = { type: 'result', action: 'station.list', count: 3 }
    const chat = vi.spyOn(assistantApi, 'chat')
      .mockReturnValueOnce(stream(meta, answer, done))
      .mockReturnValueOnce(stream(meta, partial))
      .mockReturnValueOnce(stream({ type: 'error', code: 'E_ASSISTANT_STREAM', message: '助手暂不可用' }))
      .mockReturnValueOnce(stream(meta, partial, answer, done))
    session.draft.value = '看雨量'
    await session.send()
    session.draft.value = '看站点'
    await session.send()
    await session.send()
    expect(session.streamError.value).toBe('助手暂不可用')
    expect(session.sentTexts.value).toEqual(['看雨量', '看站点'])
    expect(session.frames.value.at(-1)).toEqual(partial)
    await session.send()
    expect(new Set(chat.mock.calls.slice(1).map(([req]) => req.idempotency_key)).size).toBe(1)
    expect(session.sentTexts.value).toEqual(['看雨量', '看站点'])
    expect(session.frames.value).toEqual([meta, answer, done, meta, partial, answer, done])
  })

  it('版本化回复只收到元信息和结束标记时，保留原问题并允许重试', async () => {
    const session = useAssistantSession()
    vi.spyOn(assistantApi, 'chat').mockReturnValueOnce(stream(meta, done))
    session.draft.value = '查看站点'
    await session.send()
    expect(session.streamError.value).toContain('没有返回结果')
    expect(session.draft.value).toBe('查看站点')
  })

  it('没有结构化结果的空白回复不应清空用户问题', async () => {
    const session = useAssistantSession()
    vi.spyOn(assistantApi, 'chat').mockReturnValueOnce(stream(meta, { type: 'answer', text: ' \n ' }, done))
    session.draft.value = '查雨量'
    await session.send()
    expect(session.streamError.value).toContain('没有返回结果')
    expect(session.draft.value).toBe('查雨量')
  })

  it('清空记录保留原会话号，新对话断开原上下文并保留编辑中的问题', async () => {
    const session = useAssistantSession()
    const chat = vi.spyOn(assistantApi, 'chat').mockImplementation(() => stream(meta, answer, done))
    session.draft.value = '首轮'
    await session.send()
    session.clearTimeline()
    expect(session.sessionId.value).toBe(meta.session_id)
    session.draft.value = '新对话'
    session.newConversation()
    await session.send()
    expect(chat.mock.calls[1][0]).toMatchObject({ message: '新对话', session_id: undefined })
  })
})

describe('助手会话隔离', () => {
  it('旧缓存标签匹配但实际帧属于另一席位时，拒绝恢复错误的回答和处置选择', () => {
    setOperatorSeat('duty01')
    sessionStorage.setItem(storageKey, JSON.stringify({
      seat: 'duty01', session_id: meta.session_id, handling_warning: 'wrn_abc123',
      frames: [{ ...meta, operator_id: 'lead01' }, answer, done], sent_texts: ['原席位问题'],
    }))
    reloadAssistantSession()
    const session = useAssistantSession()
    expect(session.frames.value).toEqual([])
    expect(session.handlingWarning.value).toBe('')
    expect(sessionStorage.getItem(storageKey)).toBeNull()
  })

  it('首次选择席位保留输入，交接时清理问题、上报人、区划和旧会话', async () => {
    const session = useAssistantSession()
    const chat = vi.spyOn(assistantApi, 'chat').mockImplementation(() => stream(meta, answer, done))
    session.draft.value = '查预警'
    session.reporter.value = '测试用户'
    session.regionCode.value = '540121'
    setOperatorSeat('duty01')
    await session.send()
    expect(chat.mock.calls[0][0]).toMatchObject({ message: '查预警', reporter: '测试用户', region_code: '540121' })
    await nextTick()
    const previous = sessionStorage.getItem(storageKey)!
    session.draft.value = '初稿'
    setOperatorSeat('lead01')
    expect(session.frames.value).toEqual([])
    expect(session.sessionId.value).toBeNull()
    expect(session.regionCode.value).toBe('')
    expect(session.draft.value).toBe('')
    expect(session.reporter.value).toBe('值班员')
    expect(sessionStorage.getItem(storageKey)).toBeNull()
    sessionStorage.setItem(storageKey, previous)
    reloadAssistantSession()
    expect(session.frames.value).toEqual([])
    expect(sessionStorage.getItem(storageKey)).toBeNull()
  })

  it('使用个人令牌期间不写浏览器会话快照，服务令牌变化时清除内容', async () => {
    setOperatorSeat('lead01')
    vi.spyOn(assistantApi, 'chat').mockImplementation(() => stream(meta, answer, done))
    const session = useAssistantSession()
    session.draft.value = '助手查询'
    setAssistantKey('test-personal')
    await session.send()
    await nextTick()
    expect(session.frames.value.length).toBe(3)
    expect(sessionStorage.getItem(storageKey)).toBeNull()
    setServiceToken('test-service')
    expect(session.frames.value).toHaveLength(0)
  })

  it('浏览器拒绝访问 sessionStorage 也能正常对话并清空', async () => {
    const storage = vi.spyOn(window, 'sessionStorage', 'get').mockImplementation(() => { throw new Error('denied') })
    vi.spyOn(assistantApi, 'chat').mockImplementation(() => stream(meta, answer, done))
    const session = useAssistantSession()
    session.draft.value = '查询'
    await session.send()
    await nextTick()
    expect(session.frames.value).toEqual([meta, answer, done])
    session.newConversation()
    storage.mockRestore()
  })

  it('超出 60 帧时同步裁掉已不可见的问题，刷新后消息仍逐轮对应', async () => {
    const session = useAssistantSession()
    vi.spyOn(assistantApi, 'chat').mockImplementation(({ message }) => stream(meta, { type: 'answer', text: message }, done))
    for (let i = 0; i < 23; i++) {
      session.draft.value = `查看站点 ${i}`
      await session.send()
    }
    await nextTick()
    reloadAssistantSession()
    expect(session.frames.value).toHaveLength(60)
    expect(session.sentTexts.value).toHaveLength(20)
    expect(session.sentTexts.value[0]).toBe('查看站点 3')
    for (const turn of useConversationModel(session.frames, session.sentTexts).turns.value) {
      expect(turn.frames[1]).toEqual({ type: 'answer', text: turn.userText })
    }
  })

  it('第 60 帧截在旧轮次的结束标记时，刷新没有孤立问题，重试只覆盖末轮', async () => {
    const session = useAssistantSession()
    const chat = vi.spyOn(assistantApi, 'chat').mockImplementation(({ message }) => stream(meta, { type: 'answer', text: message }, done))
    for (let i = 0; i < 20; i++) {
      session.draft.value = `站点 ${i}`
      await session.send()
    }
    chat.mockReturnValueOnce(stream(meta, { type: 'status', text: '读取中' }))
    session.draft.value = '最新站点'
    await session.send()
    await nextTick()
    reloadAssistantSession()
    const { turns } = useConversationModel(session.frames, session.sentTexts)
    expect(turns.value[0].userText).toBe('站点 1')
    expect(turns.value[0].frames[0]).toEqual(meta)
    expect(session.draft.value).toBe('最新站点')
    await session.send()
    expect(chat.mock.calls[20][0].idempotency_key).toBe(chat.mock.calls[21][0].idempotency_key)
    expect(turns.value).toHaveLength(20)
    for (const turn of turns.value) expect(turn.frames[1]).toEqual({ type: 'answer', text: turn.userText })
  })

  it('截断点恰好落在提案时，保留该卡对应的问题和已确认回执', async () => {
    const session = useAssistantSession()
    vi.spyOn(assistantApi, 'chat')
      .mockReturnValueOnce(stream(meta, { ...proposal }, answer, done))
      .mockImplementation(({ message }) => stream(meta, { type: 'answer', text: message }, done))
    session.draft.value = '原始上报'
    await session.send()
    session.decisions[id] = { kind: 'result', result: { status: 'executed', action_id: id } }
    for (let i = 0; i < 19; i++) {
      session.draft.value = `问题 ${i}`
      await session.send()
    }
    await nextTick()
    reloadAssistantSession()
    const { turns } = useConversationModel(session.frames, session.sentTexts)
    expect(turns.value[0].userText).toBe('原始上报')
    expect(turns.value[0].frames[0]).toMatchObject({ type: 'proposal', action_id: id })
    expect(session.decisions[id]).toMatchObject({ kind: 'result', result: { status: 'executed', action_id: id } })
    expect(turns.value.at(-1)?.userText).toBe('问题 18')
  })

  it('切换席位后流迟到的提案和旧草稿不会回填至接班人的输入框或缓存', async () => {
    setOperatorSeat('lead01')
    const session = useAssistantSession()
    let release!: () => void
    const wait = new Promise<void>((resolve) => { release = resolve })
    vi.spyOn(assistantApi, 'chat').mockReturnValueOnce((async function* () {
      yield meta
      await wait
      yield proposal
      yield done
    })())
    session.draft.value = '原席位待处理'
    const previous = session.send()
    await nextTick()
    session.draft.value = '原席位草稿'
    setOperatorSeat('lead02')
    session.draft.value = '新席位草稿'
    release()
    await previous
    await nextTick()
    expect(session.draft.value).toBe('新席位草稿')
    expect(session.sessionId.value).toBeNull()
    expect(session.frames.value).toEqual([])
    expect(session.decisions[id]).toBeUndefined()
    expect(sessionStorage.getItem(storageKey)).toBeNull()
  })
})

describe('提案状态核对', () => {
  it('收到提案后即使流中断仍保留一张卡，刷新能从台账接回丢失的确认结果', async () => {
    const session = useAssistantSession()
    const read = vi.spyOn(assistantApi, 'actionStatus').mockResolvedValue(ledger('executed'))
    vi.spyOn(assistantApi, 'chat').mockReturnValueOnce(stream(meta, proposal))
    session.draft.value = '提交上报'
    await session.send()
    expect(session.draft.value).toBe('')
    expect(session.streamError.value).toContain('提案已收到')
    expect(session.recoverableQuestion.value).toBe('')
    session.decisions[id] = { kind: 'busy', operation: 'confirm' }
    await nextTick()
    reloadAssistantSession()
    const drawer = useAssistantSession()
    expect(drawer.decisions[id].kind).toBe('checking')
    await nextTick()
    expect(read).toHaveBeenCalledOnce()
    expect(drawer.decisions[id]).toMatchObject({ kind: 'result', result: { status: 'executed', action_id: id } })
  })

  it('到达有效期从后台核对，网络失败时只允许查询状态，恢复后显示准确回执', async () => {
    vi.useFakeTimers()
    const session = useAssistantSession()
    vi.spyOn(assistantApi, 'chat').mockReturnValueOnce(stream(meta, proposal, done))
    const read = vi.spyOn(assistantApi, 'actionStatus').mockRejectedValueOnce(new Error('offline'))
      .mockResolvedValueOnce(ledger('expired'))
    session.draft.value = '提交上报'
    await session.send()
    await vi.advanceTimersByTimeAsync(5000)
    expect(session.decisions[id].kind).toBe('unknown')
    await session.refreshProposal(proposal)
    expect(read).toHaveBeenCalledTimes(2)
    expect(session.decisions[id]).toMatchObject({ kind: 'result', result: { status: 'expired' } })
  })

  it('双人复核只交接待复核的提案，下一席位从后台核对票数', async () => {
    setOperatorSeat('duty01')
    const session = useAssistantSession()
    const reviews = [{ operator_id: 'duty01', role: 'duty', at: '2026-12-11T00:00:00Z' }]
    vi.spyOn(assistantApi, 'chat').mockReturnValueOnce(stream(meta, { ...proposal, review_required: 2 }, answer, done))
    vi.spyOn(assistantApi, 'actionStatus').mockResolvedValue({ ...ledger('proposed'), review_required: 2, reviewers: reviews })
    session.draft.value = '提交上报'
    await session.send()
    session.decisions[id] = { kind: 'review', result: { status: 'awaiting_review', action_id: id, reviews } }
    setOperatorSeat('lead01')
    await nextTick()
    expect(session.sessionId.value).toBeNull()
    expect(session.frames.value).toHaveLength(1)
    expect(session.sentTexts.value).toHaveLength(0)
    expect(session.decisions[id]).toMatchObject({ kind: 'review', result: { reviews } })
    clearOperatorSeat()
    expect(session.frames.value).toHaveLength(0)
  })

  it('个人令牌模式下第二人完成验证后才显示复核提案，且不写浏览器存储', async () => {
    setOperatorSeat('lead01')
    setAssistantKey('first')
    const session = useAssistantSession()
    const reviews = [{ operator_id: 'lead01', role: 'lead', at: '2026-12-11T00:00:00Z' }]
    vi.spyOn(assistantApi, 'chat').mockReturnValueOnce(stream(meta, { ...proposal, review_required: 2 }, done))
    const read = vi.spyOn(assistantApi, 'actionStatus').mockResolvedValue({
      ...ledger('proposed'), review_required: 2, reviewers: reviews, utterance: '台账原始指令', resolved_args: { region_code: '540121' },
    })
    session.draft.value = '提交上报'
    await session.send()
    session.decisions[id] = { kind: 'review', result: { status: 'awaiting_review', action_id: id, reviews } }
    setOperatorSeat('lead02')
    await nextTick()
    expect(session.frames.value).toHaveLength(0)
    expect(read).not.toHaveBeenCalled()
    setAssistantKey('second')
    await nextTick()
    expect(session.frames.value[0]).toMatchObject({ summary: '台账原始指令', args: { region_code: '540121' } })
    expect(sessionStorage.getItem(storageKey)).toBeNull()
  })

  it('接班人验证前的断线问题重试时，不移除认证后才出现的复核卡和回执', async () => {
    setOperatorSeat('lead01')
    setAssistantKey('first')
    const session = useAssistantSession()
    const reviews = [{ operator_id: 'lead01', role: 'lead', at: '2026-12-11T00:00:00Z' }]
    const chat = vi.spyOn(assistantApi, 'chat')
      .mockReturnValueOnce(stream(meta, { ...proposal, review_required: 2 }, done))
      .mockReturnValueOnce(stream(meta, { type: 'status', text: '读取中' }))
      .mockReturnValueOnce(stream(meta, answer, done))
    vi.spyOn(assistantApi, 'actionStatus').mockResolvedValue({ ...ledger('proposed'), review_required: 2, reviewers: reviews })
    session.draft.value = '提交上报'
    await session.send()
    session.decisions[id] = { kind: 'review', result: { status: 'awaiting_review', action_id: id, reviews } }
    setOperatorSeat('lead02')
    session.draft.value = '上游雨量'
    await session.send()
    setAssistantKey('second')
    await nextTick()
    expect(session.frames.value[0]).toMatchObject({ type: 'proposal', action_id: id })
    await session.send()
    const { turns } = useConversationModel(session.frames, session.sentTexts)
    expect(turns.value).toHaveLength(2)
    expect(turns.value[0].userText).toBeNull()
    expect(turns.value[0].frames[0]).toMatchObject({ type: 'proposal', action_id: id })
    expect(turns.value[1].userText).toBe('上游雨量')
    expect(session.decisions[id]).toMatchObject({ kind: 'review', result: { reviews } })
    expect(chat.mock.calls[2][0].idempotency_key).toBe(chat.mock.calls[1][0].idempotency_key)
    expect(sessionStorage.getItem(storageKey)).toBeNull()
  })

  it('提案返回其他会话号时不保留确认卡', async () => {
    const session = useAssistantSession()
    vi.spyOn(assistantApi, 'chat').mockReturnValueOnce(stream(meta, { ...proposal, session_id: 'as_wrong' }, done))
    session.draft.value = '提交上报'
    await session.send()
    expect(session.streamError.value).toContain('提案与当前会话不匹配')
    expect(session.frames.value).toEqual([meta])
    expect(session.draft.value).toBe('提交上报')
  })

  it('切换席位后原席位的核对响应不生效', async () => {
    setOperatorSeat('duty01')
    const session = useAssistantSession()
    vi.spyOn(assistantApi, 'actionStatus').mockResolvedValue(ledger('executed'))
    const pending = session.refreshProposal(proposal)
    setOperatorSeat('lead01')
    await pending
    expect(session.decisions[id]).toBeUndefined()
  })
})

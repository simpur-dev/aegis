import axios from 'axios'
import { flushPromises, mount } from '@vue/test-utils'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { defineComponent } from 'vue'

import AccessScope from '@/components/AccessScope.vue'
import { useAssistantSession } from '@/composables/useAssistantSession'
import { useEventStream } from '@/composables/useEventStream'
import { assistantApi, assistantIdentity, capabilitiesShape, type AssistantFrame } from './assistant'
import { operatorSeat } from './operatorSeat'
import { installServiceToken, setServiceToken } from './serviceToken'
import {
  accessError, accessHeaders, accessRevision, accessSignal, account, canChat, canExport, canStart,
  enforced, isDuty, leaveAccess, loginAccess, project, refreshAccess, rejectAccess, researchRequest,
  selectProject, startAccess,
} from './access'

const blank = { enforced: true, operator_id: null, person_id: null, duty_role: null, projects: [] }
const author = { project_id: 'alpha', name: '波密', can_start: true, can_export: true, revision: '1.1.1' }
const reader = { project_id: 'beta', name: '吉隆', can_start: false, can_export: false, revision: '1.1.1' }
const dual = { enforced: true, operator_id: 'test-001', person_id: 'person-001', revision: '1', duty_role: 'lead' as string | null, projects: [author, reader] }
const key = 'test-key-for-unit-only'
const keyName = 'X-Aegis-Operator-Key'
const projectName = 'X-Aegis-Project'
const headers = { 'X-Aegis-Operator': dual.operator_id, [keyName]: key }
const assistantPath = '/api/v1/assistant/capabilities'
const researchPath = '/api/v1/hazards/runs'

let stop: () => void
let active = dual
const profile = vi.fn(async (_: string, init?: RequestInit) => {
  const data = new Headers(init?.headers).get(keyName) ? active : blank
  return { ok: true, json: async () => data }
})

beforeEach(async () => {
  localStorage.clear()
  sessionStorage.clear()
  active = dual
  vi.stubGlobal('fetch', profile)
  stop = startAccess()
  await flushPromises()
})
afterEach(() => {
  stop()
  vi.restoreAllMocks()
  vi.unstubAllGlobals()
  vi.clearAllMocks()
  setServiceToken('')
})

describe('个人身份和科研项目隔离', () => {
  const question = '查询最近 5 项研究任务'
  function prepareRead() {
    const session = useAssistantSession()
    session.sessionId.value = 'as_source'
    session.sentTexts.value = ['查询预警，并查询研究任务']
    session.frames.value = [
      { type: 'meta', session_id: 'as_source', actions: [], llm_configured: false },
      { type: 'intent', action: 'research.query', step_status: 'incomplete', step_index: 2, args: {}, confidence: 1,
        note: '', decided_by: 'rule', handoff: { scope: 'project', question, steps: 1 } },
      { type: 'answer', text: '仅限值班的结果' },
    ]
    const turn = { frames: session.frames.value, userText: session.sentTexts.value[0] }
    return { session, continueOnce: () => session.continueRead('alpha', question, turn, 2) }
  }
  function chatSpy() {
    return vi.spyOn(assistantApi, 'chat').mockImplementation(async function* (): AsyncGenerator<AssistantFrame> {
      yield { type: 'meta', session_id: 'as_target', actions: [], llm_configured: false }
      yield { type: 'answer', text: '仅限科研的结果' }
      yield { type: 'done', session_id: 'as_target', latency_ms: 12, rejected_count: 0 }
    })
  }
  it('再次核验后只继续所选查询，防双击，返回原会话时不重复执行', async () => {
    await loginAccess(dual.operator_id, key)
    const spy = chatSpy()
    const { session, continueOnce } = prepareRead()
    session.draft.value = '草稿'
    await continueOnce()
    expect(spy).not.toHaveBeenCalled()
    session.draft.value = ''
    await Promise.all([continueOnce(), continueOnce()])
    expect(spy).toHaveBeenCalledTimes(1)
    const [body] = spy.mock.calls[0]
    expect(body).toMatchObject({ message: question, handoff: { project_id: 'alpha', revision: author.revision } })
    expect(body.session_id || body.region_code || body.reporter).toBeFalsy()
    expect(JSON.stringify(session.frames.value)).not.toContain('仅限值班')
    expect(session.sessionId.value).toBe('as_target')
    await session.returnToSource()
    expect(isDuty.value).toBe(true)
    expect(session.sessionId.value).toBe('as_source')
    expect(JSON.stringify(session.frames.value)).not.toContain('仅限科研')
    expect(spy).toHaveBeenCalledTimes(1)
  })

  it('项目版本变化或授权撤销时不发送，不自动降级到其他项目', async () => {
    await loginAccess(dual.operator_id, key)
    const spy = chatSpy()
    const { continueOnce } = prepareRead()
    active = { ...dual, projects: [{ ...author, revision: '2.1.1' }, reader] }
    await continueOnce()
    expect(spy).not.toHaveBeenCalled()
    active = { ...dual, projects: [reader] }
    await continueOnce()
    expect(spy).not.toHaveBeenCalled()
    expect(isDuty.value).toBe(true)
  })

  it('退出、手动换项目或撤销值班资格后不可恢复先前内容', async () => {
    await loginAccess(dual.operator_id, key)
    chatSpy()
    const { session, continueOnce } = prepareRead()
    await continueOnce()
    active = { ...dual, duty_role: null, revision: '2' }
    await session.returnToSource()
    expect(session.returnLabel.value).toBe('')
    expect(session.frames.value).toEqual([])
    expect(sessionStorage.getItem('aegis.assistant.session.v1')).toBeNull()
  })

  it('登录前不渲染业务，登录后只在内存保存凭证，切换和退出清除前一身份', async () => {
    expect(canChat.value).toBe(false)
    const bar = mount(AccessScope)
    await bar.get('[data-testid="access-operator"]').setValue(dual.operator_id)
    await bar.get('[data-testid="access-key"]').setValue(key)
    await bar.get('form').trigger('submit')
    await flushPromises()
    expect(profile).toHaveBeenLastCalledWith('/api/v1/access/me', expect.objectContaining({ headers }))
    expect(bar.text()).not.toContain(key)
    expect(isDuty.value).toBe(true)
    expect(assistantIdentity.value.seat).toBe(dual.operator_id)
    expect(accessHeaders(assistantPath)).toEqual(headers)
    expect(accessHeaders(researchPath)).toEqual({})
    const session = useAssistantSession()
    session.draft.value = '值班问题'
    session.sessionId.value = 'old-session'
    localStorage.setItem('aegis.hazard.run_ids', 'legacy')
    sessionStorage.setItem('aegis.review.draft.old', 'legacy')
    sessionStorage.setItem('aegis.assistant.session.v1', 'legacy')
    const previous = accessSignal()
    await bar.get('[data-testid="access-project"]').setValue('alpha')
    await flushPromises()
    expect(previous.aborted).toBe(true)
    expect(session.draft.value).toBe('')
    expect(session.sessionId.value).toBe(null)
    expect(session.reporter.value).toBe('')
    expect(operatorSeat.value).toBe('')
    expect(assistantIdentity.value.seat).toBe(dual.operator_id)
    expect(accessHeaders(assistantPath)).toEqual({ ...headers, [projectName]: 'alpha' })
    expect(accessHeaders(researchPath)).toEqual({ ...headers, [projectName]: 'alpha' })
    expect(accessHeaders('/api/v1/events/stream')).toEqual({})
    expect(profile).toHaveBeenLastCalledWith('/api/v1/access/me', expect.objectContaining({ headers }))
    expect(JSON.stringify([localStorage, sessionStorage])).not.toContain(key)
    expect(JSON.stringify([localStorage, sessionStorage])).not.toContain('legacy')
    expect(canStart.value && canExport.value).toBe(true)
    await bar.get('[data-testid="access-project"]').setValue('beta')
    expect(canStart.value || canExport.value).toBe(false)
    expect(bar.text()).toContain('只读')
    await bar.get('[data-testid="access-logout"]').trigger('click')
    await flushPromises()
    expect(account.value).toBe('')
    expect(accessHeaders(assistantPath)).toEqual({})
    bar.unmount()
  })

  it('仅科研身份必须显式选择项目，不能切到值班、未知项目或拿到告警指令', async () => {
    active = { ...dual, duty_role: null, projects: [reader] }
    await loginAccess(dual.operator_id, key)
    selectProject('alpha')
    expect(canChat.value).toBe(false)
    selectProject('beta')
    selectProject('')
    expect(project.value).toEqual(reader)
    expect(isDuty.value).toBe(false)
    const result = capabilitiesShape({ actions: [{action:'warning.list'}, {action:'research.query'}, {action:'research.start'}] })
    expect(result.actions.map(item => item.action)).toEqual(['research.query'])
  })

  it('服务令牌和个人凭据只附加到同源业务 URL，识别 axios 前缀并阻断科研账号的值班请求', async () => {
    await loginAccess(dual.operator_id, key)
    const http = installServiceToken(axios.create({ baseURL: '/api/v1/datasets', adapter: async config =>
      ({ status: 200, data: config.headers.toJSON(), config, statusText: 'OK', headers: {} }),
    }))
    expect((await http.get('catalog')).data).toMatchObject(headers)
    expect((await http.get('https://other.example/api/v1/assistant/chat', { headers })).data).not.toHaveProperty(keyName)
    selectProject('alpha')
    await expect(http.get('/catalog')).rejects.toThrow('无权')
    expect(accessHeaders('//other.example/api/v1/hazards/runs')).toEqual({})
    expect(accessHeaders('/api/v1/hazards/../overview')).toEqual({})
    expect(accessHeaders('/api/v1/access/me')).toEqual({})
  })

  it('切换后旧请求即使迟到 401 也不能注销新身份，已撤销项目移除所有结果', async () => {
    await loginAccess(dual.operator_id, key)
    selectProject('alpha')
    await flushPromises()
    let finish!: () => void
    const blocked = new Promise<void>(resolve => { finish = resolve })
    const http = axios.create({ adapter: async config => {
      expect(config.headers.get(projectName)).toBe('alpha')
      await blocked
      return { config, data: 'alpha-private', headers: {}, status: 200, statusText: 'OK' }
    } })
    const signal = accessSignal()
    const stale = researchRequest(http, { url: researchPath })
    selectProject('beta')
    await flushPromises()
    finish()
    await expect(stale).rejects.toThrow()
    rejectAccess(401, signal)
    expect(project.value?.project_id).toBe('beta')
    useAssistantSession().sessionId.value = 'beta-private'
    active = { ...dual, projects: [author] }
    await refreshAccess()
    expect(project.value).toBeUndefined()
    expect(account.value).toBe(dual.operator_id)
    expect(isDuty.value).toBe(true)
    expect(useAssistantSession().sessionId.value).toBe(null)
    expect(accessError.value).toContain('失效')
    selectProject('alpha')
    expect(project.value).toEqual(author)
    expect(accessHeaders(researchPath)).toEqual({ ...headers, [projectName]: 'alpha' })
  })

  it('不变的权限保留会话，项目或账户修订变更即使保留读取权限也清空旧状态', async () => {
    await loginAccess(dual.operator_id, key)
    selectProject('alpha')
    await flushPromises()
    const version = accessRevision.value
    await refreshAccess()
    expect(accessRevision.value).toBe(version)
    active = { ...dual, projects: [{ ...author, revision: '1.1.2', can_export: false }] }
    await refreshAccess()
    expect(canExport.value).toBe(false)
    expect(accessRevision.value).toBe(version + 1)
    selectProject('')
    await flushPromises()
    const signal = accessSignal()
    active = { ...dual, revision: '2' }
    await refreshAccess()
    expect(signal.aborted).toBe(true)
    setServiceToken('new-service-token')
    expect(account.value).toBe('')
  })

  it('身份错配或当前凭证失效时关闭功能并清空凭据', async () => {
    await loginAccess('mismatched', key)
    expect(canChat.value).toBe(false)
    await loginAccess(dual.operator_id, key)
    rejectAccess(401)
    expect(account.value).toBe('')
    expect(canChat.value).toBe(false)
    expect(accessError.value).toContain('失效')
  })

  it('项目模式关闭共享 SSE，拒收停止后迟到的数据帧，恢复值班重新连接', async () => {
    await loginAccess(dual.operator_id, key)
    let deliver!: (chunk: {done:boolean; value:Uint8Array}) => void
    const read = () => new Promise<{done:boolean; value:Uint8Array}>(resolve => { deliver = resolve })
    const stream = vi.fn(async (_: string, init?: RequestInit) => {
      expect(init?.headers).toMatchObject(headers)
      return { ok: true, status: 200, body: {getReader: () => ({read})} }
    })
    const component = defineComponent({ setup: () => useEventStream(10, stream), template: '<span>{{events.length}}</span>' })
    const wrapper = mount(component)
    await flushPromises()
    selectProject('alpha')
    expect(stream.mock.calls[0]?.[1]?.signal?.aborted).toBe(true)
    deliver({done:false, value:new TextEncoder().encode('data: {"trace_id":"old"}\n\n')})
    await flushPromises()
    expect(wrapper.text()).toBe('0')
    expect(stream).toHaveBeenCalledOnce()
    selectProject('')
    await flushPromises()
    expect(stream).toHaveBeenCalledTimes(2)
    wrapper.unmount()
  })

  it('演示模式忽略任何项目名称，不保留不存在的个人身份', async () => {
    leaveAccess()
    profile.mockResolvedValueOnce({ ok: true, json: async () => ({ ...blank, enforced: false }) })
    await refreshAccess()
    expect(enforced.value).toBe(false)
    expect(project.value).toBeUndefined()
    expect(canChat.value).toBe(true)
  })
})

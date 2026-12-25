/**
 * 助手契约层的两类钉子。
 *
 * ① 能力面形状兜底：缺字段时页面读的是"读到了但这项没有"，不是白屏。
 *    这里钉的是 `example` 会不会在归一化时被丢掉——丢掉的话建议条全部禁用，
 *    页面看起来"有 12 个动作但一个都点不动"，而那正是本次要修的缺陷原样。
 * ② 非 2xx 的原因还原：`/chat`（fetch）与其余三条（axios）必须都翻成人话。
 */

import axios, { AxiosError } from 'axios'
import { describe, expect, it, vi } from 'vitest'

import { readRepoFile } from '@/testing/repoSource'

import {
  ASSISTANT_ENDPOINTS,
  AssistantApiError,
  CHAT_LIMITS,
  assistantKeyPresent,
  capabilitiesShape,
  createAssistantApiClient,
  isAbortError,
  preflightChat,
  setAssistantKey,
  streamChat,
  verifyAssistantKey,
  type ChatResponseLike,
} from './assistant'
import { clearOperatorSeat, installOperatorHeader, setOperatorSeat } from './operatorSeat'
import { authRejected, clearServiceToken, setServiceToken } from './serviceToken'

function rawAction(overrides: Record<string, unknown> = {}): Record<string, unknown> {
  return {
    action: 'warning.list',
    title: '查询预警',
    domain: 'warning',
    required_role: 'duty',
    needs_confirm: false,
    reversible: false,
    allowed: true,
    denied_reason: null,
    example: '最近发布了哪些预警',
    ...overrides,
  }
}

describe('capabilitiesShape 的 example', () => {
  it('原样带出后端给的示例句', () => {
    const caps = capabilitiesShape({ actions: [rawAction()] })
    expect(caps.actions[0]?.example).toBe('最近发布了哪些预警')
  })

  it('后端没给时兜底成空串而不是 undefined', () => {
    const caps = capabilitiesShape({ actions: [rawAction({ example: undefined })] })
    expect(caps.actions[0]?.example).toBe('')
  })

  it('示例句类型不对也不崩（非字符串按空串处理）', () => {
    const caps = capabilitiesShape({ actions: [rawAction({ example: 12 })] })
    expect(caps.actions[0]?.example).toBe('')
  })
})

/**
 * 第二类钉子：非 2xx 的**原因**必须到界面上。
 *
 * 真机测出来的原样是：贴一段 2001 字的文本发对话，页面只说
 * "对话中断：对话请求失败（HTTP 422）"——后端那句
 * `String should have at most 2000 characters` 整段被丢了。
 * `/chat`（fetch）与其余三条（axios）此前各有自己的写法，两边都得钉住。
 */

function responseOf(status: number, body: unknown): ChatResponseLike {
  return {
    ok: status < 400,
    status,
    body: null,
    json: async () => body,
    text: async () => JSON.stringify(body),
  }
}

async function firstError(status: number, body: unknown): Promise<AssistantApiError> {
  try {
    // HTTP 错误必须在第一帧之前抛出。
    await streamChat({ message: 'x' }, { fetchImpl: async () => responseOf(status, body) }).next()
  } catch (error) {
    expect(error).toBeInstanceOf(AssistantApiError)
    return error as AssistantApiError
  }
  throw new Error('预期抛出 AssistantApiError，实际流程走通了')
}

describe('非 2xx 的原因还原', () => {
  it('/chat 的 422 数组带出字段中文名与后端原文', async () => {
    const error = await firstError(422, {
      detail: [{ loc: ['body', 'message'], msg: 'String should have at most 2000 characters', type: 'string_too_long' }],
    })
    expect(error.status).toBe(422)
    expect(error.message).toBe('对话请求失败（HTTP 422）：对话内容（message）：String should have at most 2000 characters')
  })

  it('/chat 的 503 读的是后端那句装配事实，不是 HTTP 码', async () => {
    const error = await firstError(503, { detail: { code: 'E_ASSISTANT_UNAVAILABLE', message: '语义交互服务未装配（assistant）' } })
    expect(error.message).toBe('对话请求失败（HTTP 503）：语义交互服务未装配（assistant）')
    expect(error.code).toBe('E_ASSISTANT_UNAVAILABLE')
  })

  it('认不出形状的响应体回落到 HTTP 码那句，不显示空原因', async () => {
    const error = await firstError(400, '不是 JSON 也不像校验错误')
    expect(error.message).toBe('对话请求失败（HTTP 400）：不是 JSON 也不像校验错误')
  })

  it('axios 那三条同样翻原因（confirm 的 action_id 模式错）', async () => {
    const instance = axios.create({
      baseURL: '/',
      adapter: async (config) => {
        throw new AxiosError('request failed', 'ERR_BAD_REQUEST', config, {}, {
          status: 422,
          statusText: 'error',
          headers: {},
          data: { detail: [{ loc: ['body', 'action_id'], msg: "String does not match '^act_[0-9a-f]{6,24}$'" }] },
          config,
        })
      },
    })
    await expect(createAssistantApiClient(instance).confirm('bad')).rejects.toThrow(
      '助手接口调用失败（HTTP 422）：动作号（action_id）：String does not match \'^act_[0-9a-f]{6,24}$\'',
    )
  })

  it('没有响应体时保留 axios 自己的话（超时/连不上不能被翻成空原因）', async () => {
    const instance = axios.create({
      baseURL: '/',
      adapter: async (config) => {
        throw new AxiosError('timeout of 20000ms exceeded', 'ECONNABORTED', config)
      },
    })
    const error = await createAssistantApiClient(instance)
      .capabilities()
      .then(() => null)
      .catch((caught: unknown) => caught as AssistantApiError)
    expect(error?.status).toBe(0)
    expect(error?.message).toContain('timeout of 20000ms exceeded')
  })

  it('路由没挂载（404 且 detail 是纯文本）仍判为"出口未启用"', async () => {
    const instance = axios.create({
      baseURL: '/',
      adapter: async (config) => {
        throw new AxiosError('request failed', 'ERR_BAD_REQUEST', config, {}, {
          status: 404,
          statusText: 'error',
          headers: {},
          data: { detail: 'Not Found' },
          config,
        })
      },
    })
    const error = await createAssistantApiClient(instance)
      .capabilities()
      .then(() => null)
      .catch((caught: unknown) => caught as AssistantApiError)
    expect(error?.code).toBe('')
    expect(error?.status).toBe(404)
  })
})

/**
 * 主动停止不是网络故障：面板据此说"已停止接收这一轮"而不是"对话中断"。
 * fetch 与 reader 两条拒绝路径都必须是原样的 AbortError。
 */
describe('主动停止的语义', () => {
  it('fetch 因 AbortSignal 拒绝时原样上抛，不翻成"请求未发出"', async () => {
    const abortError = new DOMException('The user aborted a request.', 'AbortError')
    const failing = streamChat(
      { message: '查预警' },
      {
        fetchImpl: async () => {
          throw abortError
        },
      },
    )
    await expect(failing.next()).rejects.toBe(abortError)
    expect(isAbortError(abortError)).toBe(true)
  })

  it('读流中途被中止：AbortError 从 reader 直接穿出', async () => {
    const abortError = new DOMException('aborted', 'AbortError')
    const body = {
      getReader: () => ({
        read: async (): Promise<{ done: boolean; value?: Uint8Array }> => {
          throw abortError
        },
        cancel: async () => undefined,
      }),
    }
    const failing = streamChat(
      { message: '查预警' },
      { fetchImpl: async () => ({ ...responseOf(200, null), body }) },
    )
    await expect(failing.next()).rejects.toBe(abortError)
  })
})

describe('SSE 分片和异常恢复', () => {
  afterEach(() => vi.useRealTimers())

  it('不同字节边界下跨包中文、心跳、多行 data 和结束标记只产出一份原始回复', async () => {
    const bytes = new TextEncoder().encode(
      ': keep-alive\r\n\r\ndata: {"type":"meta","session_id":"as_test"}\n\ndata: {"type":"answer",\r\ndata: "text":"雨量 0 ㎜，𠮷野"}\r\n\r\n'
      + ': keep-alive\n\ndata: {"type":"done","session_id":"as_test"}\n\n',
    )
    for (let n = 1; n <= 80; n++) {
      let offset = 0
      const read = async () => {
        if (offset >= bytes.length) return { done: true }
        const start = offset
        offset += n
        return { done: false, value: bytes.slice(start, offset) }
      }
      const frames = []
      for await (const frame of streamChat({ message: '查询' }, {
        fetchImpl: async () => ({ ...responseOf(200, null), body: { getReader: () => ({ read }) } }),
      })) frames.push(frame)
      expect(frames).toEqual([
        { type: 'meta', session_id: 'as_test' },
        { type: 'answer', text: '雨量 0 ㎜，𠮷野' },
        { type: 'done', session_id: 'as_test' },
      ])
    }
  })

  it('200 的 JSON 代理错误不冒充成功空流，也不展示网关原文', async () => {
    const cancel = vi.fn().mockResolvedValue(undefined)
    const read = vi.fn().mockResolvedValue({ done: true })
    const cursor = streamChat({ message: '查雨量' }, {
      fetchImpl: async () => ({
        ...responseOf(200, { detail: '网关内部原文' }),
        headers: new Headers({ 'content-type': 'application/json; charset=utf-8' }),
        body: { getReader: () => ({ read, cancel }) },
      }),
    })
    await expect(cursor.next()).rejects.toThrow('未返回对话流')
    expect(cancel).toHaveBeenCalledOnce()
  })

  it('提案的复核记录必须是有席位号的数组，异常帧不能使后续合法内容丢失', async () => {
    const proposal = {
      type: 'proposal', action_id: 'act_abc123', session_id: 'as_test', action: 'warning.revoke',
      summary: '撤回预警', args: {}, status: 'proposed', expires_in_seconds: 300, review_required: 2,
    }
    const value = new TextEncoder().encode([
      { ...proposal, reviews: {} }, { ...proposal, reviews: [null] }, { ...proposal, reviews: [{}] },
      { ...proposal, reviews: [{ operator_id: 'lead01', role: 'lead', at: '2026-12-11T14:00:00Z' }] },
      { type: 'done', session_id: 'as_test' },
    ].map(row => 'data: ' + JSON.stringify(row) + '\n\n').join(''))
    const read = vi.fn().mockResolvedValueOnce({ done: false, value }).mockResolvedValue({ done: true })
    const output = []
    for await (const frame of streamChat({ message: '撤回预警' }, {
      fetchImpl: async () => ({ ...responseOf(200, null), body: { getReader: () => ({ read }) } }),
    })) output.push(frame.type)
    expect(output).toEqual(['error', 'error', 'error', 'proposal', 'done'])
  })

  it('确认接口复核票损坏时发出回执待核对信号，避免将坏数据提交给界面', async () => {
    const client = createAssistantApiClient(axios.create({
      adapter: async config => ({
        config, headers: {}, status: 200, statusText: 'OK',
        data: { action_id: 'act_abc123', status: 'awaiting_review', review_required: 2, reviews: [null] },
      }),
    }))
    await expect(client.confirm('act_abc123')).rejects.toMatchObject({ status: 0 })
  })

  it('中文跨字节分包、CRLF、心跳与无尾空行都能读完', async () => {
    const bytes = new TextEncoder().encode(
      ': keep-alive\r\n\r\ndata: {"type":"intent","action":null}\r\n\r\ndata: {"type":"answer","text":"山洪"}',
    )
    let i = 0
    const reader = {
      read: async () => i === bytes.length ? { done: true } : { done: false, value: bytes.slice(i, ++i) },
      cancel: vi.fn().mockResolvedValue(undefined),
    }
    const output = []
    for await (const frame of streamChat({ message: '查预警' }, {
      fetchImpl: async () => ({ ...responseOf(200, null), body: { getReader: () => reader } }),
    })) output.push(frame)
    expect(output).toEqual([{ type: 'intent', action: null }, { type: 'answer', text: '山洪' }])
    expect(reader.cancel).toHaveBeenCalledOnce()
  })

  it('非法 JSON 不回显内容，损坏的提案不生成确认卡，done 之后的帧一律忽略', async () => {
    const value = new TextEncoder().encode([
      'data: 损坏的原文',
      'data: {"type":"proposal","action_id":"../invalid"}',
      'data: {"type":"done","session_id":"as_chat"}',
      'data: {"type":"answer","text":"忽略"}\n\n',
    ].join('\n\n'))
    const read = vi.fn().mockResolvedValueOnce({ done: false, value }).mockResolvedValue({ done: true })
    const output = []
    for await (const frame of streamChat({ message: '查预警' }, {
      fetchImpl: async () => ({ ...responseOf(200, null), body: { getReader: () => ({ read }) } }),
    })) output.push(frame)
    expect(output.map((frame) => frame.type)).toEqual(['error', 'error', 'done'])
    expect(JSON.stringify(output)).not.toContain('损坏的原文')
    expect(read).toHaveBeenCalledOnce()
  })

  it('心跳能延长等待，连续静默触发超时并释放 reader', async () => {
    vi.useFakeTimers()
    const cancel = vi.fn().mockResolvedValue(undefined)
    let signal: AbortSignal | undefined
    const chat = streamChat({ message: '查预警' }, {
      fetchImpl: async (_, init) => {
        signal = init?.signal ?? undefined
        const read = vi.fn()
          .mockImplementationOnce(() => new Promise((resolve) => setTimeout(() => resolve({
            done: false, value: new TextEncoder().encode(': keep-alive\n\n'),
          }), 10_000)))
          .mockImplementationOnce(() => new Promise((_, reject) => {
            signal?.addEventListener('abort', () => reject(new DOMException('已停止', 'AbortError')))
          }))
        return { ...responseOf(200, null), body: { getReader: () => ({ read, cancel }) } }
      },
    })
    const result = expect(chat.next()).rejects.toThrow('长时间没有响应')
    await vi.advanceTimersByTimeAsync(40_000)
    expect(signal?.aborted).toBe(false)
    await vi.advanceTimersByTimeAsync(5_000)
    await result
    expect(cancel).toHaveBeenCalledOnce()
  })
})

describe('助手个人令牌', () => {
  afterEach(() => {
    clearOperatorSeat()
    clearServiceToken()
    authRejected.value = false
    vi.unstubAllGlobals()
  })

  it('个人令牌拒绝与服务令牌失效分别提示，只有后者影响全局登录提示', async () => {
    const keyError = await firstError(401, { detail: { code: 'E_OPERATOR_KEY_LOCKED', message: '内部错误文本' } })
    expect(keyError.message).toContain('已锁定')
    expect(keyError.code).toBe('E_OPERATOR_KEY_LOCKED')
    expect(authRejected.value).toBe(false)
    const serviceError = await firstError(401, { detail: { code: 'E_UNAUTHORIZED' } })
    expect(serviceError.message).toContain('服务令牌')
    expect(authRejected.value).toBe(true)
  })

  it('点击确认后同一事件循环换席位，尚未发出的请求被取消，不向新席位传递个人令牌', async () => {
    const seen: unknown[] = []
    const instance = axios.create({
      adapter: async config => {
        seen.push([config.method, config.headers.get('X-Aegis-Operator'), config.headers.get('X-Aegis-Operator-Key')])
        return { config, data: {}, status: 200, statusText: 'OK', headers: {} }
      },
    })
    installOperatorHeader(instance)
    const client = createAssistantApiClient(instance)
    setOperatorSeat('lead01')
    setAssistantKey('previous-key')
    const confirming = client.confirm('act_abc123')
    setOperatorSeat('duty01')
    await expect(confirming).rejects.toMatchObject({ status: 0 })
    await client.capabilities()
    expect(seen).toEqual([['get', 'duty01', undefined]])
  })

  it.each(['chat', 'verify'])('切换席位后，迟到的 %s 401 不能污染新席位的全局认证状态', async (mode) => {
    setOperatorSeat('lead01')
    const detail = { detail: { code: 'E_UNAUTHORIZED' } }
    const delayed = vi.fn(async () => {
      setOperatorSeat('lead02')
      return detail
    })
    vi.stubGlobal('fetch', vi.fn().mockResolvedValue({ ...responseOf(401, detail), json: delayed }))
    const result = mode === 'chat' ? streamChat({ message: '查雨情' }).next() : verifyAssistantKey('candidate')
    await expect(result).rejects.toThrow()
    expect(delayed).toHaveBeenCalledOnce()
    expect(authRejected.value).toBe(false)
    expect(assistantKeyPresent.value).toBe(false)
  })

  it('校验成功后仅在助手的 axios 与 SSE 头中携带，浏览器存储无副本', async () => {
    setOperatorSeat('lead01')
    const fakeFetch = vi.fn().mockResolvedValue(responseOf(200, { strong_auth: true, key_verified: true }))
    vi.stubGlobal('fetch', fakeFetch)
    await verifyAssistantKey(' fake-personal-key ')
    expect(fakeFetch.mock.calls[0][1].headers).toMatchObject({
      'X-Aegis-Operator': 'lead01', 'X-Aegis-Operator-Key': 'fake-personal-key',
    })
    expect(assistantKeyPresent.value).toBe(true)
    let axiosKey: unknown
    const client = createAssistantApiClient(axios.create({
      adapter: async (config) => {
        axiosKey = config.headers.get('X-Aegis-Operator-Key')
        return { data: { strong_auth: true, key_verified: true }, status: 200, statusText: 'OK', headers: {}, config }
      },
    }))
    expect(await client.capabilities()).toMatchObject({ strong_auth: true, key_verified: true })
    expect(axiosKey).toBe('fake-personal-key')
    await expect(client.chat({ message: '查询' }).next()).rejects.toThrow('没有可读流')
    expect(fakeFetch.mock.calls[1][1].headers['X-Aegis-Operator-Key']).toBe('fake-personal-key')
    expect(JSON.stringify([localStorage, sessionStorage])).not.toContain('fake-personal-key')
    setOperatorSeat('duty01')
    expect(assistantKeyPresent.value).toBe(false)
    await client.capabilities()
    expect(axiosKey).toBeUndefined()
    setAssistantKey('temporary')
    setServiceToken('test')
    expect(assistantKeyPresent.value).toBe(false)
  })

  it('未验证的新令牌不能替换已生效的令牌，拒绝内容不会回显个人令牌', async () => {
    setOperatorSeat('lead01')
    setAssistantKey('previous')
    const fakeFetch = vi.fn()
      .mockResolvedValueOnce(responseOf(200, { strong_auth: true, key_verified: false }))
      .mockResolvedValueOnce(responseOf(401, { detail: { message: 'failed-private' } }))
      .mockResolvedValueOnce(responseOf(200, {}))
    vi.stubGlobal('fetch', fakeFetch)
    await expect(verifyAssistantKey('unverified')).rejects.toThrow('未确认')
    await expect(verifyAssistantKey('failed-private')).rejects.toThrow('认证失败，请核对当前席位与令牌。')
    await expect(streamChat({ message: '查询' }).next()).rejects.toThrow('没有可读流')
    expect(fakeFetch.mock.calls[2][1].headers['X-Aegis-Operator-Key']).toBe('previous')
  })

  it('验证途中切换席位，即使切回来也不接受旧结果', async () => {
    vi.stubGlobal('fetch', vi.fn().mockResolvedValue(responseOf(200, { strong_auth: true, key_verified: true })))
    await expect(verifyAssistantKey('candidate')).rejects.toThrow('值班席位')
    setOperatorSeat('lead01')
    const result = verifyAssistantKey('candidate')
    setOperatorSeat('duty01')
    setOperatorSeat('lead01')
    await expect(result).rejects.toThrow('已变化')
    expect(assistantKeyPresent.value).toBe(false)
  })
})

describe('端点清单', () => {
  it('路径与后端路由一致（会话回读退役，确认改成动作资源）', () => {
    expect(ASSISTANT_ENDPOINTS.capabilities).toBe('/api/v1/assistant/capabilities')
    expect(ASSISTANT_ENDPOINTS.chat).toBe('/api/v1/assistant/chat')
    expect(ASSISTANT_ENDPOINTS.actions).toBe('/api/v1/assistant/actions')
    expect(ASSISTANT_ENDPOINTS.action('act_abc123')).toBe('/api/v1/assistant/actions/act_abc123')
    expect(ASSISTANT_ENDPOINTS.confirm('act_abc123')).toBe('/api/v1/assistant/actions/act_abc123/confirm')
    expect(ASSISTANT_ENDPOINTS.revoke('act_abc123')).toBe('/api/v1/assistant/actions/act_abc123/revoke')
  })
})

/**
 * 本地口径与后端源码对账（跨端漂移门禁）。
 *
 * 抄来的数字最坏的地方是"悄悄过期"：后端把上限从 2000 调到 800，前端还在按 2000 放行，
 * 症状是"贴着上限写的一句话莫名失败"。所以这里不写死期望值，直接读 `assistant_api.py` 比对；
 * 解析不到约束时抛错，不让门禁空跑成绿色。
 */
describe('CHAT_LIMITS 与后端 ChatRequest 对账', () => {
  const source = readRepoFile('backend', 'src', 'aegis', 'api', 'assistant_api.py')

  function fieldLine(name: string): string {
    const start = source.indexOf('class ChatRequest(')
    if (start < 0) throw new Error('assistant_api.py 里找不到 class ChatRequest：请求体重命名了，门禁要跟着改')
    const block = source.slice(start, source.indexOf('class ConfirmRequest', start))
    const match = block.match(new RegExp(`^[ \\t]+${name}: .*$`, 'm'))
    if (match === null) throw new Error(`后端 ChatRequest 里没有 ${name} 这一格：口径变了`)
    return match[0]
  }

  function intOf(line: string, key: 'min_length' | 'max_length'): number {
    const match = line.match(new RegExp(`${key}=(\\d[\\d_]*)`))
    if (match === null) throw new Error(`后端那行没写 ${key}：${line.trim()}`)
    return Number(match[1]?.replace(/_/g, ''))
  }

  function patternOf(line: string): string {
    const match = line.match(/pattern=(?:r)?"([^"]+)"/) ?? line.match(/pattern=(_[A-Z_]+)/)
    if (match === null) throw new Error(`后端那行没写 pattern：${line.trim()}`)
    if (match[1] !== undefined && match[1].startsWith('_')) {
      const constant = source.match(new RegExp(`${match[1]} = r?"([^"]+)"`))
      if (constant === null) throw new Error(`后端引用了 ${match[1]}，但源码里没找到它的定义`)
      return constant[1] as string
    }
    return match[1] as string
  }

  it('消息长度上下界与后端一致', () => {
    const line = fieldLine('message')
    expect(CHAT_LIMITS.message.min).toBe(intOf(line, 'min_length'))
    expect(CHAT_LIMITS.message.max).toBe(intOf(line, 'max_length'))
  })

  it('上报人名义上下界与后端一致', () => {
    const line = fieldLine('reporter')
    expect(CHAT_LIMITS.reporter.min).toBe(intOf(line, 'min_length'))
    expect(CHAT_LIMITS.reporter.max).toBe(intOf(line, 'max_length'))
  })

  it('区划代码的正则与后端同一条', () => {
    expect(CHAT_LIMITS.region_code.pattern.source).toBe(patternOf(fieldLine('region_code')))
  })

  it('幂等键长度上下界与后端一致', () => {
    const line = fieldLine('idempotency_key')
    expect(CHAT_LIMITS.idempotency_key.min).toBe(intOf(line, 'min_length'))
    expect(CHAT_LIMITS.idempotency_key.max).toBe(intOf(line, 'max_length'))
  })
})

/**
 * 发出前拦一次：这些形状在后端都是 422，差别只是"要不要等一个来回才知道"。
 */
describe('preflightChat', () => {
  it('人名按 Unicode 字符计算，粘贴遇到孤立代理字符或空字节时就地提醒', () => {
    expect(preflightChat({ message: '上报', reporter: '𠮷' })).toContain('上报人')
    expect(preflightChat({ message: '上报', reporter: '𠮷野' })).toBe('')
    expect(preflightChat({ message: '雨量' + String.fromCharCode(0xd800) })).toContain('对话内容')
    expect(preflightChat({ message: '上报', reporter: '扎' + String.fromCharCode(0) + '西' })).toContain('上报人')
  })
  it('合法的一条放行', () => {
    expect(preflightChat({ message: '最近发布了哪些预警', reporter: '值班员', region_code: '540121' })).toBe('')
  })

  it('空消息拦下，并带出后端那句 1..2000', () => {
    expect(preflightChat({ message: '' })).toBe(`对话内容为空：后端要求 ${CHAT_LIMITS.message.min}..${CHAT_LIMITS.message.max} 字，这一条没有发出去。`)
  })

  it('刚好到上限的放行，多一字拦下（边界不能靠感觉）', () => {
    const atLimit = '预'.repeat(CHAT_LIMITS.message.max)
    expect(preflightChat({ message: atLimit })).toBe('')
    expect(preflightChat({ message: `${atLimit}预` })).toContain(`${CHAT_LIMITS.message.max + 1} 字`)
  })

  it('上报人名义 1 字拦下、2 字放行', () => {
    expect(preflightChat({ message: '查预警', reporter: '李' })).toContain('上报人名义「李」')
    expect(preflightChat({ message: '查预警', reporter: '扎西' })).toBe('')
  })

  it('区划代码小写、过短、含连字符都拦下（后端要 6..24 位大写字母数字）', () => {
    for (const bad of ['54012a', '54012', '5401-21', '5401 21']) {
      expect(preflightChat({ message: '查预警', region_code: bad }), bad).toContain(`区划代码「${bad}」`)
    }
    expect(preflightChat({ message: '查预警', region_code: '540121' })).toBe('')
    expect(preflightChat({ message: '查预警', region_code: 'A'.repeat(24) })).toBe('')
  })

  it('幂等键按 8..64 字拦下：短一个、长一个都在本地说明', () => {
    const pad = (length: number) => 'k'.repeat(length)
    expect(preflightChat({ message: '查预警', idempotency_key: pad(CHAT_LIMITS.idempotency_key.min - 1) })).toContain(
      `幂等键长度 ${CHAT_LIMITS.idempotency_key.min - 1}`,
    )
    expect(preflightChat({ message: '查预警', idempotency_key: pad(CHAT_LIMITS.idempotency_key.min) })).toBe('')
    expect(preflightChat({ message: '查预警', idempotency_key: pad(CHAT_LIMITS.idempotency_key.max) })).toBe('')
    expect(preflightChat({ message: '查预警', idempotency_key: pad(CHAT_LIMITS.idempotency_key.max + 1) })).toContain(
      `幂等键长度 ${CHAT_LIMITS.idempotency_key.max + 1}`,
    )
  })

  it('可选键留空等于不填，不会被 min_length 判死', () => {
    expect(preflightChat({ message: '查预警', reporter: '', region_code: '', idempotency_key: '' })).toBe('')
  })

  it('会话号不在这里挡：它是后端给的，本地拒绝会把整场对话锁死', () => {
    expect(preflightChat({ message: '查预警', session_id: 'not a valid id' })).toBe('')
  })
})

/**
 * 幂等键必须真的进到报文里：`toChatBody` 是白名单收敛，漏掉一格的表现是
 * "页面以为重发命中了同一笔，后端每次都新建一张待确认卡"，而两边都不报错。
 */
describe('对话报文里的幂等键', () => {
  it('带键时原样进 JSON 报文', async () => {
    let body: Record<string, unknown> = {}
    const capture = async (_input: string, init?: RequestInit): Promise<ChatResponseLike> => {
      body = JSON.parse(String(init?.body ?? '{}')) as Record<string, unknown>
      return responseOf(200, {})
    }
    await expect(
      streamChat({ message: '查预警', idempotency_key: 'chat_0123456789abcdef' }, { fetchImpl: capture }).next(),
    ).rejects.toThrow()
    expect(body.idempotency_key).toBe('chat_0123456789abcdef')
  })

  it('不带键时报文里没有这一格（后端 extra="forbid"，空串也会被 min_length 判死）', async () => {
    let body: Record<string, unknown> = {}
    const capture = async (_input: string, init?: RequestInit): Promise<ChatResponseLike> => {
      body = JSON.parse(String(init?.body ?? '{}')) as Record<string, unknown>
      return responseOf(200, {})
    }
    await expect(streamChat({ message: '查预警' }, { fetchImpl: capture }).next()).rejects.toThrow()
    expect('idempotency_key' in body).toBe(false)
  })
})

/**
 * 席位头是写动作的前提：后端 `/chat` 读 `X-Aegis-Operator` 才能把提案落给具体席位。
 * 真机复现过：面板只带服务令牌，后端拿到 operator=None，所有写动作在提案前就被拒，
 * 能力面也永远全灰。
 */
describe('席位头随 /chat 发出', () => {
  afterEach(() => clearOperatorSeat())

  async function captureHeaders(): Promise<Record<string, string>> {
    let headers: Record<string, string> = {}
    const capture = async (_input: string, init?: RequestInit): Promise<ChatResponseLike> => {
      headers = (init?.headers ?? {}) as Record<string, string>
      return responseOf(200, {})
    }
    // 200 但没有可读流，首次读帧即失败。此时请求头已经发出。
    await expect(streamChat({ message: '查预警' }, { fetchImpl: capture }).next()).rejects.toThrow()
    return headers
  }

  it('选了席位时带上 X-Aegis-Operator', async () => {
    setOperatorSeat('duty-01')
    expect((await captureHeaders())['X-Aegis-Operator']).toBe('duty-01')
  })

  it('没选席位时不带这个头（由后端说"需要有效席位"）', async () => {
    clearOperatorSeat()
    expect((await captureHeaders())['X-Aegis-Operator']).toBeUndefined()
  })

  it('axios 那三条（能力面/确认/撤销）也带席位头，且换席位后立刻生效', async () => {
    const seen: Array<string | null> = []
    const instance = axios.create({
      baseURL: '/',
      adapter: async (config) => {
        seen.push(config.headers.get('X-Aegis-Operator') as string | null)
        return { data: {}, status: 200, statusText: 'ok', headers: {}, config }
      },
    })
    installOperatorHeader(instance)

    setOperatorSeat('duty-01')
    await instance.get('/x')
    setOperatorSeat('lead-01')
    await instance.get('/x')

    expect(seen).toEqual(['duty-01', 'lead-01'])
  })
})

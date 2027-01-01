/**
 * 值班席位头（X-Aegis-Operator）安装单测。
 *
 * 现场信息页的核签走工作流决策接口，后端要求值班员及以上席位；
 * 这条用例钉住"拦截器在请求时读当前席位"与"默认工作流客户端装了席位头"两件事。
 */

import type { AxiosRequestConfig } from 'axios'
import axios from 'axios'
import { afterEach, beforeEach, describe, expect, it } from 'vitest'

import { clearOperatorSeat, installOperatorHeader, OPERATOR_HEADER, operatorSeat, setOperatorSeat } from '@/api/operatorSeat'
import { readRepoFile } from '@/testing/repoSource'

function headerOf(config: AxiosRequestConfig, name: string): string | undefined {
  const headers = config.headers as { get?: (key: string) => unknown } | undefined
  if (headers && typeof headers.get === 'function') {
    const value = headers.get(name)
    return value == null ? undefined : String(value)
  }
  return undefined
}

function capturingInstance() {
  const seen: AxiosRequestConfig[] = []
  const instance = axios.create({
    baseURL: '/',
    adapter: async (config) => {
      seen.push(config)
      return { data: {}, status: 200, statusText: 'OK', headers: {}, config }
    },
  })
  installOperatorHeader(instance)
  return { instance, seen }
}

beforeEach(() => {
  clearOperatorSeat()
})

afterEach(() => {
  clearOperatorSeat()
})

describe('值班席位请求头', () => {
  it('请求时才读当前席位：没选不发头，选了发，换了发新的，清空后不发', async () => {
    const { instance, seen } = capturingInstance()
    await instance.get('/a')
    expect(headerOf(seen[0]!, OPERATOR_HEADER)).toBeUndefined()

    setOperatorSeat(' duty01 ')
    expect(operatorSeat.value).toBe('duty01')
    await instance.get('/b')
    expect(headerOf(seen[1]!, OPERATOR_HEADER)).toBe('duty01')

    setOperatorSeat('lead01')
    await instance.get('/c')
    expect(headerOf(seen[2]!, OPERATOR_HEADER)).toBe('lead01')

    clearOperatorSeat()
    await instance.get('/d')
    expect(headerOf(seen[3]!, OPERATOR_HEADER)).toBeUndefined()
  })

  it('默认工作流客户端装了席位头：核签请求不用各调用方自己拼', () => {
    const source = readRepoFile('frontend', 'src', 'api', 'workflow', 'client.ts')
    const factory = /export function createDefaultWorkflowClient[\s\S]*?\n\}/.exec(source)?.[0] ?? ''
    expect(factory).toMatch(/installServiceToken\(http\)\s*\n\s*installOperatorHeader\(http\)/)
  })
})

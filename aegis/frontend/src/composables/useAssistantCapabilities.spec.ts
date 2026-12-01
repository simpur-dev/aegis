import { afterEach, describe, expect, it, vi } from 'vitest'

import { assistantApi } from '@/api/assistant'
import { clearOperatorSeat, setOperatorSeat } from '@/api/operatorSeat'

import { resetAssistantCapabilities, useAssistantCapabilities } from './useAssistantCapabilities'

afterEach(async () => {
  clearOperatorSeat()
  await Promise.resolve()
  vi.restoreAllMocks()
  resetAssistantCapabilities()
})

describe('能力面跟随席位', () => {
  it('换席位后重新读一份，按钮的 allowed 不会停在上一个角色', async () => {
    const spy = vi.spyOn(assistantApi, 'capabilities').mockResolvedValue({
      llm_configured: false,
      actions: [],
      session_ttl_seconds: 1800,
      confirm_ttl_seconds: 300,
      control_actions_persistent: true,
    })

    setOperatorSeat('duty-01')
    await vi.waitFor(() => expect(spy).toHaveBeenCalledTimes(1))

    setOperatorSeat('lead-01')
    await vi.waitFor(() => expect(spy).toHaveBeenCalledTimes(2))

    expect(useAssistantCapabilities().capabilities.value).not.toBeNull()
  })

  it('换席位后，旧席位迟到的响应不会覆盖新席位', async () => {
    const caps = { llm_configured: false, actions: [], session_ttl_seconds: 1800, confirm_ttl_seconds: 300, control_actions_persistent: true }
    let releaseOld!: () => void
    const old = new Promise<typeof caps>((resolve) => { releaseOld = () => resolve({ ...caps, session_ttl_seconds: 300 }) })
    const spy = vi.spyOn(assistantApi, 'capabilities').mockReturnValueOnce(old).mockResolvedValue(caps)

    setOperatorSeat('duty-01')
    await vi.waitFor(() => expect(spy).toHaveBeenCalledTimes(1))
    setOperatorSeat('lead-01')
    await vi.waitFor(() => expect(useAssistantCapabilities().capabilities.value?.session_ttl_seconds).toBe(1800))
    releaseOld()
    await old
    expect(useAssistantCapabilities().capabilities.value?.session_ttl_seconds).toBe(1800)
  })
})

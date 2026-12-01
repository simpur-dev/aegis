import { describe, expect, it } from 'vitest'

import { preferredBasemapMode } from './external'

describe('统一底图', () => {
  it('在线时两个场景默认使用高德，忽略未知链接参数', () => {
    expect(preferredBasemapMode(true, undefined)).toBe('amap')
    expect(preferredBasemapMode(true, 'unknown')).toBe('amap')
  })

  it('兼容离线链接，并在高德不可用时回退到本地地形', () => {
    expect(preferredBasemapMode(true, 'offline')).toBe('offline')
    expect(preferredBasemapMode(false, 'amap')).toBe('offline')
  })
})

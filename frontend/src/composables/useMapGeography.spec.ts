import { afterEach, describe, expect, it, vi } from 'vitest'
import mapApi from '@/api/map'
import { useMapGeography } from './useMapGeography'

const anchor = { code: '540121', name_zh: '林周县', lon: 91.26, lat: 29.89 }
const zones = { type: 'FeatureCollection', features: [] }

describe('地图定位资源', () => {
  afterEach(() => { vi.restoreAllMocks() })

  it('同一轮并发复用请求，重复编码拒收并只重试失败图层', async () => {
    const points = vi.spyOn(mapApi, 'regionAnchors').mockResolvedValueOnce([anchor, anchor]).mockResolvedValue({ items: [anchor] })
    const shapes = vi.spyOn(mapApi, 'hazardZones').mockResolvedValue(zones)
    const map = useMapGeography()
    const first = map.geography()
    expect(map.geography()[0]).toBe(first[0])
    expect(map.updateGeography(...await Promise.allSettled(first))[0]).toContain('格式异常')
    expect(map.anchors.value).toEqual([])
    expect(map.hazardDocument.value).toEqual(zones)
    expect(map.updateGeography(...await Promise.allSettled(map.geography()))).toEqual([])
    expect(map.anchors.value).toEqual([anchor])
    expect(points).toHaveBeenCalledTimes(2)
    expect(shapes).toHaveBeenCalledTimes(1)
  })

  it('强制刷新之前的请求较晚失败时不会清除新缓存', async () => {
    let reject!: (reason: Error) => void
    const slow = new Promise<never>((_, fail) => { reject = fail })
    const points = vi.spyOn(mapApi, 'regionAnchors').mockReturnValueOnce(slow).mockResolvedValue([anchor])
    vi.spyOn(mapApi, 'hazardZones').mockResolvedValue(zones)
    const map = useMapGeography()
    const previous = Promise.allSettled(map.geography())
    map.clearGeography()
    map.updateGeography(...await Promise.allSettled(map.geography()))
    reject(new Error('旧请求已断开'))
    await previous
    map.updateGeography(...await Promise.allSettled(map.geography()))
    expect(points).toHaveBeenCalledTimes(2)
    expect(map.geoHint.value).toBe('')
  })

  it('缺少配置会明确提示并移除旧位置', async () => {
    vi.spyOn(mapApi, 'regionAnchors').mockResolvedValueOnce([anchor]).mockResolvedValue({ status: 'unconfigured' })
    vi.spyOn(mapApi, 'hazardZones').mockResolvedValue({ status: 'unconfigured' })
    const map = useMapGeography()
    map.updateGeography(...await Promise.allSettled(map.geography()))
    expect(map.anchors.value).toHaveLength(1)
    map.clearGeography()
    map.updateGeography(...await Promise.allSettled(map.geography()))
    expect(map.anchors.value).toHaveLength(0)
    expect(map.geoHint.value).toBe('定位点与分区未配置')
  })
})

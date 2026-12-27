import { flushPromises, mount } from '@vue/test-utils'
import { afterEach, beforeEach, expect, it, vi } from 'vitest'

import AmapMap from './AmapMap.vue'
import { loadAmap, type AMapNamespace } from './amap'
import { DEFAULT_LAYER_VISIBILITY } from './entities'

vi.mock('./amap', () => ({ loadAmap: vi.fn() }))

function layer() {
  const events = new Map<string, () => void>()
  return {
    on: (name: string, fn: () => void) => events.set(name, fn),
    fire: (name: string) => events.get(name)?.(),
  }
}

async function openMap() {
  const satellite = layer()
  const map = {
    ...layer(), getZoom: () => 6, destroy: vi.fn(),
    getCenter: () => ({ getLng: () => 89, getLat: () => 31 }), getPitch: () => 0, getRotation: () => 0,
    getBounds: () => ({
      getSouthWest: () => ({ getLng: () => 85, getLat: () => 28 }),
      getNorthEast: () => ({ getLng: () => 93, getLat: () => 35 }),
    }),
  }
  vi.mocked(loadAmap).mockResolvedValue({
    Map: function () { return map },
    TileLayer: { Satellite: function () { return satellite } },
  } as unknown as AMapNamespace)
  const view = vi.fn()
  const failure = vi.fn()
  const wrapper = mount(AmapMap, { attrs: { onView: view, onFailure: failure }, props: {
    plan: { stations: [], warnings: [], reach: [], hazards: [], clusters: [], clustered: false },
    camera: {
      center: { lon: 89, lat: 31 }, zoom: 6, pitch: 0, heading: 0, mainlandChina: true, immediately: true,
      bounds: { west: 85, south: 28, east: 93, north: 35 },
    },
    visibility: DEFAULT_LAYER_VISIBILITY, basemapStyle: 'satellite', compact: false, profile: [], profileIndex: 0,
  } })
  await flushPromises()
  return { wrapper, map, satellite, view, failure }
}

beforeEach(() => { vi.useFakeTimers({ toFake: ['setTimeout', 'clearTimeout', 'requestAnimationFrame', 'cancelAnimationFrame'] }) })
afterEach(() => { vi.useRealTimers() })

it('首个视野等卫星图层完成后再交给总览，后续移动正常上报', async () => {
  const { wrapper, map, satellite } = await openMap()
  map.fire('resize')
  map.fire('complete')
  map.fire('moveend')
  vi.advanceTimersByTime(100)
  expect(wrapper.emitted('view')).toBeUndefined()
  satellite.fire('complete')
  vi.advanceTimersByTime(50)
  expect(wrapper.emitted('view')).toHaveLength(1)
  map.fire('moveend')
  expect(wrapper.emitted('view')).toHaveLength(2)
  wrapper.unmount()
})

it('只有整图通知时可以显示，卸载后忽略迟到的事件', async () => {
  const { wrapper, map, satellite, view, failure } = await openMap()
  map.fire('complete')
  vi.advanceTimersByTime(1500)
  expect(view).toHaveBeenCalledTimes(1)
  wrapper.unmount()
  satellite.fire('complete')
  vi.advanceTimersByTime(16000)
  expect(view).toHaveBeenCalledTimes(1)
  expect(failure).not.toHaveBeenCalled()
})

it('切换底图后，上一张卫星图的延迟完成事件不能提前移除预览', async () => {
  const { wrapper, map, satellite, view } = await openMap()
  map.fire('complete')
  const road = { ...map, ...layer() }
  vi.mocked(loadAmap).mockResolvedValue({ Map: function () { return road } } as unknown as AMapNamespace)
  await wrapper.setProps({ basemapStyle: 'road' })
  await flushPromises()
  satellite.fire('complete')
  vi.advanceTimersByTime(1500)
  expect(map.destroy).toHaveBeenCalledTimes(1)
  expect(view).not.toHaveBeenCalled()
  road.fire('complete')
  vi.advanceTimersByTime(50)
  expect(view).toHaveBeenCalledTimes(1)
  wrapper.unmount()
})

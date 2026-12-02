import { flushPromises, mount } from '@vue/test-utils'
import { describe, expect, it, vi } from 'vitest'

import MapWeatherPanel from './MapWeatherPanel.vue'

vi.mock('vue-router', () => ({
  useRoute: () => ({ query: { at: '2024-09-30', compare: '2024-09-28' } }),
}))
vi.mock('@/api/map', () => ({
  default: {
    rainCatalog: vi.fn(async () => ({ daily_years: [2024], hourly_available: false })),
    rainDaily: vi.fn(async () => ({
      source: 'CHM_PRE V2',
      file: 'fixture',
      grid: { lats: [28.3], lons: [85.4, 85.5], step_lat: 0.1, step_lon: 0.1 },
      points: [],
      frames: [
        { end: '2024-09-28', values: [17, null], peak: 17, source_record: 'reference-observation' },
        { end: '2024-09-30', values: [3, 8], peak: 8, source_record: 'main-observation' },
      ],
    })),
  },
}))
vi.mock('./rainTexture', () => ({
  createNativeRainTexture: vi.fn(() => null),
  createRainTexture: vi.fn(() => null),
}))

describe('地图雨量对照', () => {
  it('在高德主时刻与对照切换时同步格点读数、时间和记录来源', async () => {
    const wrapper = mount(MapWeatherPanel, {
      props: {
        mode: 'daily',
        picked: 'weather-cell-0-0',
        compact: false,
        warningsVisible: false,
        splitComparison: false,
        split: 0.5,
      },
      global: { stubs: { RouterLink: true, Teleport: true } },
    })
    try {
      await flushPromises()
      const reading = wrapper.get('[data-testid="rain-visible-reading"]')
      const cell = wrapper.get('[data-testid="rain-cell-detail"]')
      expect(reading.text()).toContain('2024-09-30')
      expect(reading.text()).toContain('3mm')
      expect(cell.text()).toContain('对照 17 mm')

      const referenceButton = wrapper.findAll('button').find((button) => button.text() === '对照 2024-09-28')!
      await referenceButton.trigger('click')

      expect(reading.text()).toContain('2024-09-28')
      expect(reading.text()).toContain('17mm')
      expect(cell.text()).toContain('主时刻 3 mm')
      expect(wrapper.get('details code').text()).toBe('reference-observation')
      expect(wrapper.get('.weather-footer').text()).toContain('1/2 格有值')
    } finally {
      wrapper.unmount()
    }
  })
})

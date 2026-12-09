import type { LngLat } from './entities'
import type { MapCameraView } from './viewer'

export const TIBET_DISPLAY_VIEW: MapCameraView = {
  target: { lon: 89.15, lat: 30.45 },
  heading: 8,
  pitch: -55,
  rangeM: 2_820_000,
}

export interface TibetPlace {
  id: string
  label: string
  lonlat: LngLat
}

export const TIBET_PLACES: readonly TibetPlace[] = [
  { id: 'tibet-place-lhasa', label: '拉萨', lonlat: { lon: 91.1175, lat: 29.647 } },
  { id: 'tibet-place-ngari', label: '阿里地区', lonlat: { lon: 80.105, lat: 32.503 } },
  { id: 'tibet-place-nagqu', label: '那曲', lonlat: { lon: 92.052, lat: 31.477 } },
  { id: 'tibet-place-shigatse', label: '日喀则', lonlat: { lon: 88.88, lat: 29.269 } },
  { id: 'tibet-place-nyingchi', label: '林芝', lonlat: { lon: 94.363, lat: 29.648 } },
  { id: 'tibet-place-qamdo', label: '昌都', lonlat: { lon: 97.173, lat: 31.14 } },
]

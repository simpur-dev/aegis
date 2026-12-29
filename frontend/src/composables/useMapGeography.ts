import { computed, ref } from 'vue'

import mapApi, { isMissingResource, normalizeAnchors, type RegionAnchorDto } from '@/api/map'
import { buildHazardZoneLayer, toLngLat } from '@/components/map/entities'

/** 按资源合并并行读取。刷新后到达的旧失败不能让新请求丢失缓存。 */
function resource<T>(request: () => Promise<T>) {
  let current: Promise<T> | undefined
  function load(): Promise<T> {
    if (current) return current
    const pending = request().then(data => {
      if (!data || typeof data !== 'object') throw new Error('地图资源格式异常')
      return data
    }).catch(error => {
      if (current === pending) current = undefined
      throw error
    })
    current = pending
    return pending
  }
  return { load, clear: () => { current = undefined } }
}

/** 总览与独立地图采用相同的锚点、分区校验规则。调用方在检查选区序号后再应用结果。 */
export function useMapGeography() {
  const anchors = ref<RegionAnchorDto[]>([])
  const hazardDocument = ref<unknown>(null)
  const anchorFile = resource(() => mapApi.regionAnchors())
  const zoneFile = resource(() => mapApi.hazardZones())
  const geography = () => [anchorFile.load(), zoneFile.load()] as const
  function clearGeography() {
    anchorFile.clear()
    zoneFile.clear()
  }

  const geoState = ref({ anchors: '读取中', zones: '读取中' })
  const geoHint = computed(() => {
    const { anchors: points, zones } = geoState.value
    if (points === '未配置' && zones === '未配置') return '定位点与分区未配置'
    if (points === '未配置' || zones === '未配置') return points === '未配置' ? '定位点未配置' : '分区未配置'
    return [points, zones].some(value => value.includes('异常')) ? '图层读取异常' : ''
  })

  function updateGeography(anchor: PromiseSettledResult<unknown>, zone: PromiseSettledResult<unknown>) {
    function missing(result: PromiseSettledResult<unknown>): boolean {
      if (result.status === 'rejected') return isMissingResource(result.reason)
      return (result.value as { status?: string } | null)?.status === 'unconfigured'
    }
    const messages: string[] = []
    const state = { anchors: '', zones: '' }
    if (missing(anchor)) {
      state.anchors = '未配置'
      anchors.value = []
    } else if (anchor.status === 'fulfilled') {
      const raw = Array.isArray(anchor.value) ? anchor.value : (anchor.value as { items?: unknown[] })?.items
      const points = normalizeAnchors(anchor.value).filter(point => toLngLat(point.lon, point.lat))
      if (!Array.isArray(raw) || raw.length !== points.length || new Set(points.map(point => point.code)).size !== points.length) {
        state.anchors = '格式异常'
        anchorFile.clear()
      } else {
        anchors.value = points
        state.anchors = points.length + ' 个'
      }
    } else state.anchors = '读取异常'
    if (missing(zone)) {
      state.zones = '未配置'
      hazardDocument.value = { type: 'FeatureCollection', features: [] }
    } else if (zone.status === 'fulfilled') {
      const { polygons, rejected } = buildHazardZoneLayer(zone.value)
      hazardDocument.value = zone.value
      state.zones = polygons.length + ' 个' + (rejected.length ? '，' + rejected.length + ' 个异常' : '')
      if (rejected.length) zoneFile.clear()
    } else state.zones = '读取异常'
    geoState.value = state
    if (state.anchors === '未配置' || state.anchors.includes('异常')) messages.push('区域定位点' + state.anchors + '，已有站点坐标仍可使用。')
    if (state.zones === '未配置' || state.zones.includes('异常')) messages.push('灾害分区' + state.zones + '，请以研判记录为准。')
    return messages
  }

  return { anchors, hazardDocument, geoState, geoHint, geography, updateGeography, clearGeography }
}

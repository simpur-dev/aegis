// Validate the two optional, WGS84 duty layers before publishing static assets.
// With --from, copy only the requested layers from an operator-supplied directory.
import { existsSync, mkdirSync, readFileSync, renameSync, writeFileSync } from 'node:fs'
import { join, resolve } from 'node:path'
import { fileURLToPath } from 'node:url'

export const layers = {
  'region-anchors.json': { status: 'unconfigured', items: [] },
  'hazard-zones.geojson': { status: 'unconfigured', type: 'FeatureCollection', features: [] },
}

function validPoint(lon, lat) {
  return Number.isFinite(lon) && Number.isFinite(lat) && Math.abs(lon) <= 180 && Math.abs(lat) <= 90 && !!(lon || lat)
}

function validRing(ring) {
  return Array.isArray(ring) && ring.length >= 4 &&
    ring.every(point => Array.isArray(point) && validPoint(point[0], point[1])) &&
    ring[0][0] === ring.at(-1)[0] && ring[0][1] === ring.at(-1)[1] &&
    new Set(ring.map(point => point.slice(0, 2).join(','))).size >= 3
}

export function checkOverlay(name, data, required = false) {
  const points = name === 'region-anchors.json'
  const rows = points ? (Array.isArray(data) ? data : data?.items) : data?.features
  if (!Array.isArray(rows) || (!points && data?.type !== 'FeatureCollection')) throw Error(name + ' 文件结构不正确')
  if (data?.status === 'unconfigured') {
    if (required || rows.length) throw Error(name + ' 未配置或声明与内容不符')
    return '未配置'
  }
  if (data?.crs && data.crs !== 'WGS84' && data.crs !== 'EPSG:4326') throw Error(name + ' 须先转换至 WGS84')
  const ids = new Set()
  for (const [index, row] of rows.entries()) {
    const invalid = () => { throw Error(name + ' 第 ' + (index + 1) + ' 条无效或编号重复') }
    if (points) {
      if (typeof row?.code !== 'string' || !/^[0-9A-Z]{6,24}$/.test(row.code) ||
          ids.has(row.code) || !validPoint(row.lon, row.lat)) invalid()
      ids.add(row.code)
    } else {
      const { type, coordinates } = row?.geometry ?? {}
      const polygons = type === 'MultiPolygon' ? coordinates : type === 'Polygon' ? [coordinates] : []
      if (row?.type !== 'Feature' || !Array.isArray(polygons) || !polygons.length ||
          !polygons.every(polygon => Array.isArray(polygon) && polygon.length && polygon.every(validRing))) invalid()
      const id = row.properties?.id ?? row.id
      if (id != null && ids.has(String(id))) invalid()
      if (id != null) ids.add(String(id))
    }
  }
  if (required && !rows.length) throw Error(name + ' 严格模式要求提供业务要素')
  return rows.length + ' 条'
}

export function prepareOverlays(dest, source, required = false) {
  const files = Object.entries(layers).map(([name, empty]) => {
    const target = join(dest, name)
    const from = source && join(source, name)
    const file = from && existsSync(from) ? from : target
    const raw = existsSync(file) ? readFileSync(file, 'utf8') : JSON.stringify(empty, null, 2) + '\n'
    const state = checkOverlay(name, JSON.parse(raw), required)
    return { target, raw, state, name, replace: file !== target || !existsSync(target) }
  })
  if (source && !files.some(item => item.replace && existsSync(join(source, item.name)))) throw Error('指定目录没有地理文件')
  mkdirSync(dest, { recursive: true })
  for (const item of files) {
    if (item.replace) {
      const stage = item.target + '.' + process.pid + '.tmp'
      writeFileSync(stage, item.raw, { flag: 'wx' })
      renameSync(stage, item.target)
    }
    console.log(item.name, item.state)
  }
}

if (process.argv[1] && resolve(process.argv[1]) === fileURLToPath(import.meta.url)) {
  const i = process.argv.indexOf('--from')
  if (i >= 0 && !process.argv[i + 1]) throw Error('请指定已核验的图层目录')
  prepareOverlays(fileURLToPath(new URL('../public/basemaps/', import.meta.url)),
    i >= 0 ? resolve(process.argv[i + 1]) : undefined, process.env.AEGIS_REQUIRE_OVERLAYS === '1')
}

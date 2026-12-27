import assert from 'node:assert/strict'
import { mkdtempSync, readFileSync, rmSync, writeFileSync } from 'node:fs'
import { tmpdir } from 'node:os'
import { join } from 'node:path'
import test from 'node:test'
import { checkOverlay, layers, prepareOverlays } from './prepare-map-overlays.mjs'

const anchors = 'region-anchors.json'
const zones = 'hazard-zones.geojson'
const point = { code: '540121', lon: 91, lat: 30 }
const ring = [[91, 30], [92, 30], [92, 31], [91, 30]]
const polygon = { type: 'Feature', id: 1, geometry: { type: 'Polygon', coordinates: [ring] } }
const collection = (...features) => ({ type: 'FeatureCollection', features })

test('区分未配置、空集和严格部署', () => {
  for (const [name, data] of Object.entries(layers)) {
    assert.equal(checkOverlay(name, data), '未配置')
    assert.throws(() => checkOverlay(name, data, true), /未配置/)
  }
  assert.equal(checkOverlay(zones, collection()), '0 条')
  assert.throws(() => checkOverlay(zones, collection(), true), /业务要素/)
  assert.throws(() => checkOverlay(anchors, { ...layers[anchors], items: [point] }), /内容不符/)
})

test('定位点拒收重复编号、异常坐标和未转换的坐标系', () => {
  assert.equal(checkOverlay(anchors, { crs: 'EPSG:4326', items: [point] }, true), '1 条')
  assert.throws(() => checkOverlay(anchors, [point, point]), /重复/)
  assert.throws(() => checkOverlay(anchors, [{ ...point, lat: 91 }]), /无效/)
  assert.throws(() => checkOverlay(anchors, { crs: 'GCJ02', items: [point] }), /WGS84/)
})

test('分区支持 Polygon 和 MultiPolygon，拒收开环及重复要素', () => {
  const multi = { ...polygon, id: 2, geometry: { type: 'MultiPolygon', coordinates: [[ring]] } }
  assert.equal(checkOverlay(zones, collection(polygon, multi), true), '2 条')
  assert.throws(() => checkOverlay(zones, collection(polygon, polygon)), /重复/)
  const broken = { ...polygon, geometry: { type: 'Polygon', coordinates: [[...ring.slice(0, 3), [93, 32]]] } }
  assert.throws(() => checkOverlay(zones, collection(broken)), /无效/)
})

test('第二份文件核验失败时保留已部署的定位点', t => {
  const root = mkdtempSync(join(tmpdir(), 'aegis-overlays-'))
  t.after(() => rmSync(root, { recursive: true, force: true }))
  const dest = join(root, 'public')
  prepareOverlays(dest)
  const previous = readFileSync(join(dest, anchors), 'utf8')
  writeFileSync(join(root, anchors), JSON.stringify([point]))
  writeFileSync(join(root, zones), JSON.stringify(collection(polygon, polygon)))
  assert.throws(() => prepareOverlays(dest, root, true), /重复/)
  assert.equal(readFileSync(join(dest, anchors), 'utf8'), previous)
  writeFileSync(join(root, zones), JSON.stringify(collection(polygon)))
  prepareOverlays(dest, root, true)
  assert.deepEqual(JSON.parse(readFileSync(join(dest, anchors), 'utf8')), [point])
})

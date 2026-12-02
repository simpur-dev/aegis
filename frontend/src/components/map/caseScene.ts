import type { Cartesian3, Matrix4 } from 'cesium'

import {
  caseApi, type CaseLocation, type CasePreset, type ElevationReading, type TerrainSampleBlock, type TerrainSampleGrid,
} from '@/api/cases'
import { atamiColors } from '@/theme/tokens'
import { loadCesium } from './viewer'

export interface TerrainReading extends ElevationReading {
  lon: number
  lat: number
  threshold_m: number
  difference_m: number | null
}

export type TerrainPick = TerrainReading | null | 'reference' | 'error'

export function sampleAddress(grid: TerrainSampleGrid, x: number, y: number) {
  const column = Math.round((x - grid.origin_x) / grid.step_m)
  const row = Math.round((y - grid.origin_y) / grid.step_m)
  if (column < 0 || row < 0 || column >= grid.columns || row >= grid.rows) return null
  return {
    blockX: Math.floor(column / grid.block_size), blockY: Math.floor(row / grid.block_size),
    column: column % grid.block_size, row: row % grid.block_size,
  }
}

export interface CaseScene {
  showEpoch(url: string, options: {
    referenceUrl?: string | null
    onDraw: () => void
    onReferenceDraw: () => void
  }): Promise<void>
  flyTo(preset: CasePreset, animate: boolean, overhead?: boolean): void
  zoom(direction: -1 | 1): void
  profileMarker(point: CaseLocation | null): void
  setActive(active: boolean): void
  destroy(): void
}

export async function createCaseScene(
  host: HTMLElement,
  anchor: CaseLocation,
  sampleIndexUrl: string,
  onPick: (reading: TerrainPick) => void,
  onRenderError: () => void,
  onHeading: (degrees: number) => void,
): Promise<CaseScene> {
  const C = await loadCesium()
  const viewer = new C.Viewer(host, {
    globe: false,
    geocoder: false,
    animation: false,
    timeline: false,
    sceneModePicker: false,
    baseLayerPicker: false,
    fullscreenButton: false,
    homeButton: false,
    infoBox: false,
    navigationHelpButton: false,
    selectionIndicator: false,
    requestRenderMode: true,
    maximumRenderTimeChange: Infinity,
    shadows: false,
    scene3DOnly: true,
    contextOptions: { webgl: { alpha: true } },
  })
  viewer.screenSpaceEventHandler.removeInputAction(C.ScreenSpaceEventType.LEFT_DOUBLE_CLICK)
  viewer.scene.backgroundColor = C.Color.TRANSPARENT
  if (viewer.scene.skyAtmosphere) viewer.scene.skyAtmosphere.show = false
  if (viewer.scene.skyBox) viewer.scene.skyBox.show = false
  if (viewer.scene.sun) viewer.scene.sun.show = false
  if (viewer.scene.moon) viewer.scene.moon.show = false
  viewer.scene.screenSpaceCameraController.minimumZoomDistance = 25
  viewer.scene.screenSpaceCameraController.maximumZoomDistance = 9_000

  const origin = C.Cartesian3.fromDegrees(anchor.lon, anchor.lat, anchor.height_m)
  const points = viewer.scene.primitives.add(new C.PointPrimitiveCollection())
  const marker = points.add({
    position: origin,
    color: C.Color.fromCssColorString(atamiColors['case-terrain-marker']),
    outlineColor: C.Color.fromCssColorString(atamiColors['case-terrain-backdrop']),
    pixelSize: 13,
    outlineWidth: 2,
    disableDepthTestDistance: Infinity,
    show: false,
  })
  let model: Awaited<ReturnType<typeof C.Cesium3DTileset.fromUrl>> | undefined
  let reference: typeof model
  let detailOrigin = origin
  let epochRequest = 0
  let pickRequest = 0
  let controller: AbortController | undefined
  let grid: TerrainSampleGrid | undefined
  let matrix: Matrix4 | undefined
  let destroyed = false
  const blocks = new Map<string, TerrainSampleBlock>()

  function requestRender() { if (!destroyed) viewer.scene.requestRender() }
  function screenSpaceError(moving: boolean) {
    const nearTerrain = C.Cartesian3.distance(viewer.camera.positionWC, detailOrigin) < 720
    return moving ? 22 : nearTerrain ? (host.clientWidth < 600 ? 9 : 5) : 18
  }
  function quality(moving: boolean) {
    if (destroyed) return
    const narrow = host.clientWidth < 600
    viewer.resolutionScale = moving ? (narrow ? 0.65 : 0.78) : (narrow ? 0.85 : 1)
    if (model) model.maximumScreenSpaceError = screenSpaceError(moving)
    requestRender()
  }

  async function pick(point: Cartesian3) {
    const attempt = ++pickRequest
    controller?.abort()
    const operation = new AbortController()
    controller = operation
    try {
      grid ??= await caseApi.samples(sampleIndexUrl, operation.signal)
      if (operation.signal.aborted) return
      const samples = grid
      matrix ??= C.Matrix4.fromArray(samples.ecef_to_local)
      const local = C.Matrix4.multiplyByPoint(matrix, point, new C.Cartesian3())
      const address = sampleAddress(samples, local.x, local.y)
      if (!address) { onPick(null); return }
      const { blockX, blockY, column, row } = address
      const relative = sampleIndexUrl.slice(0, sampleIndexUrl.lastIndexOf('/') + 1)
      const name = blockX + '-' + blockY + '.json'
      let block = blocks.get(name)
      if (!block) {
        block = await caseApi.block(relative + name, operation.signal)
        if (operation.signal.aborted) return
        if (blocks.size >= 4) {
          const oldest = blocks.keys().next().value
          if (oldest !== undefined) blocks.delete(oldest)
        }
        blocks.set(name, block)
      }
      if (attempt !== pickRequest || destroyed) return
      if (column >= block.width || row >= block.height) { onPick(null); return }
      const index = row * block.width + column
      const position = C.Cartographic.fromCartesian(point)
      onPick({
        lon: C.Math.toDegrees(position.longitude),
        lat: C.Math.toDegrees(position.latitude),
        before_m: block.before_m[index] ?? null,
        after_m: block.after_m[index] ?? null,
        difference_m: block.difference_m[index] ?? null,
        threshold_m: samples.threshold_m,
      })
    } catch {
      if (!operation.signal.aborted && !destroyed && attempt === pickRequest) onPick('error')
    }
  }

  const clicks = new C.ScreenSpaceEventHandler(viewer.canvas)
  clicks.setInputAction(({ position }: { position: { x: number; y: number } }) => {
    if (!viewer.scene.pickPositionSupported) return
    const pixel = new C.Cartesian2(position.x, position.y)
    const hit = viewer.scene.pick(pixel, 1, 1)
    if (reference && hit?.primitive === reference) {
      pickRequest++
      controller?.abort()
      onPick('reference')
      return
    }
    const point = viewer.scene.pickPosition(pixel)
    if (point) {
      void pick(point)
      return
    }
    pickRequest++
    controller?.abort()
    onPick(null)
  }, C.ScreenSpaceEventType.LEFT_CLICK)
  const resize = new ResizeObserver(() => { viewer.resize(); quality(false) })
  resize.observe(host)
  viewer.camera.moveStart.addEventListener(() => quality(true))
  viewer.camera.moveEnd.addEventListener(() => quality(false))
  let heading = -1
  viewer.scene.postRender.addEventListener(() => {
    const next = Math.round(C.Math.toDegrees(viewer.camera.heading))
    if (next === heading) return
    heading = next
    onHeading(next)
  })
  viewer.scene.renderError.addEventListener(onRenderError)
  viewer.canvas.addEventListener('webglcontextlost', onRenderError)
  quality(false)

  return {
    async showEpoch(url, { referenceUrl, onDraw, onReferenceDraw }) {
      const revision = ++epochRequest
      const isCurrent = () => revision === epochRequest && !destroyed
      const nextReference = referenceUrl
        ? C.Cesium3DTileset.fromUrl(referenceUrl, { maximumScreenSpaceError: 24 }).catch(() => undefined)
        : undefined
      const next = await C.Cesium3DTileset.fromUrl(url, {
        maximumScreenSpaceError: screenSpaceError(false),
        cullRequestsWhileMoving: false,
        foveatedScreenSpaceError: false,
        cacheBytes: 48 * 1024 * 1024,
        maximumCacheOverflowBytes: 16 * 1024 * 1024,
      }).catch((error: unknown) => {
        void nextReference?.then((layer) => layer?.destroy())
        throw error
      })
      if (!isCurrent()) {
        next.destroy()
        void nextReference?.then((layer) => layer?.destroy())
        return
      }
      if (model) viewer.scene.primitives.remove(model)
      if (reference) viewer.scene.primitives.remove(reference)
      reference = undefined
      model = viewer.scene.primitives.add(next)
      let drew = false
      const removeListener = next.tileVisible.addEventListener(() => {
        removeListener()
        drew = true
        if (isCurrent()) onDraw()
      })
      next.tileFailed.addEventListener(() => {
        if (!drew && isCurrent()) onRenderError()
      })
      void nextReference?.then((layer) => {
        if (!layer) return
        if (!isCurrent()) { layer.destroy(); return }
        reference = viewer.scene.primitives.add(layer)
        const stop = layer.tileVisible.addEventListener(() => {
          stop()
          if (isCurrent()) onReferenceDraw()
        })
        requestRender()
      })
      requestRender()
    },
    flyTo(preset, animate, overhead = false) {
      viewer.camera.cancelFlight()
      const { lon, lat, height_m } = preset.target
      detailOrigin = C.Cartesian3.fromDegrees(lon, lat, height_m)
      const sphere = new C.BoundingSphere(detailOrigin, 1)
      // The survey follows a long valley. Fit its length across a wide canvas.
      const heading = preset.id === 'overview' && host.clientWidth / host.clientHeight >= 1.6 ? 220 : preset.heading
      const range = preset.id === 'overview' && host.clientWidth < 600 ? preset.range_m * 0.9 : preset.range_m
      const offset = new C.HeadingPitchRange(C.Math.toRadians(heading), C.Math.toRadians(overhead ? -89 : preset.pitch), range)
      if (animate) viewer.camera.flyToBoundingSphere(sphere, { duration: 0.8, offset })
      else {
        viewer.resize()
        viewer.camera.viewBoundingSphere(sphere, offset)
      }
      requestRender()
    },
    zoom(direction) {
      const amount = Math.min(1_000, Math.max(40, C.Cartesian3.distance(viewer.camera.positionWC, origin) * 0.18))
      viewer.camera.zoomIn(direction * amount)
      requestRender()
    },
    profileMarker(point) {
      marker.show = point !== null
      if (point) marker.position = C.Cartesian3.fromDegrees(point.lon, point.lat, point.height_m)
      requestRender()
    },
    setActive(active) {
      if (destroyed || active === viewer.useDefaultRenderLoop) return
      viewer.useDefaultRenderLoop = active
      if (!active) viewer.camera.cancelFlight()
      else requestRender()
    },
    destroy() {
      if (destroyed) return
      destroyed = true
      controller?.abort()
      resize.disconnect()
      viewer.canvas.removeEventListener('webglcontextlost', onRenderError)
      clicks.destroy()
      viewer.destroy()
    },
  } satisfies CaseScene
}

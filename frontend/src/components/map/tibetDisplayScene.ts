import type { ImageryLayer, SingleTileImageryProvider, Viewer } from 'cesium'
import { colorSlots } from '@/theme/tokens'
import { createRegionFocusTexture } from './regionFocusTexture'
import boundary from './tibet-display-boundary.json'
import { TIBET_PLACES, type TibetPlace } from './tibetDisplay'

export type MapDragMode = 'pan' | 'rotate'

const satelliteBounds = { west: 77.5, south: 26.5, east: 100, north: 37 }

export function createTibetDisplay(
  cesium: typeof import('cesium'),
  viewer: Viewer,
  hasTerrain: boolean,
  onHeading?: (heading: number) => void,
) {
  const { scene } = viewer
  const { globe, screenSpaceCameraController: controller } = scene
  const originalRotate = controller.rotateEventTypes
  const originalTilt = controller.tiltEventTypes
  const originalTerrainDepthTest = globe.depthTestAgainstTerrain
  const decorated = new cesium.CustomDataSource('tibet-display')
  const selected = new cesium.CustomDataSource('tibet-display-selection')
  const colors = colorSlots.dark
  const markerColor = cesium.Color.fromCssColorString(colors['map-display-marker'])
  const rimColor = cesium.Color.fromCssColorString(colors['map-display-rim'])
  const ink = cesium.Color.fromCssColorString(colors['map-display-mid'])
  let active = false
  let ready = false
  let satelliteOnly = false
  let detailVisible = false
  let countyLines: InstanceType<typeof cesium.GroundPolylinePrimitive> | undefined
  let placeDisplay: ReturnType<typeof selected.entities.getById>
  let north = -1
  let dragMode: MapDragMode = 'pan'
  let satellite: ImageryLayer | undefined
  let satelliteProvider: SingleTileImageryProvider | undefined
  let focusedSatellite: ImageryLayer | undefined
  let satelliteRequested = false
  let focusRequested = false
  let smallViewport: boolean | undefined
  const geometryCredit = new cesium.Credit('区划示意：Natural Earth、geoBoundaries')

  decorated.show = false
  selected.show = false
  void viewer.dataSources.add(decorated)
  void viewer.dataSources.add(selected)

  function addPlaces(): void {
    for (const place of TIBET_PLACES) {
      decorated.entities.add({
        id: place.id,
        position: cesium.Cartesian3.fromDegrees(place.lonlat.lon, place.lonlat.lat),
        point: { pixelSize: 6, color: rimColor, outlineWidth: 2, outlineColor: ink, heightReference: cesium.HeightReference.CLAMP_TO_GROUND },
        label: {
          text: place.label, font: '600 14px "Microsoft YaHei", sans-serif', fillColor: cesium.Color.WHITE,
          style: cesium.LabelStyle.FILL_AND_OUTLINE, outlineColor: ink, outlineWidth: 3,
          horizontalOrigin: cesium.HorizontalOrigin.LEFT, pixelOffset: new cesium.Cartesian2(8, 0),
          heightReference: cesium.HeightReference.CLAMP_TO_GROUND,
          disableDepthTestDistance: Number.POSITIVE_INFINITY,
        },
      })
    }
  }

  function pickId(id: string, entity: unknown): string | null | undefined {
    if (!active) return undefined
    if (decorated.entities.getById(id) === entity || selected.entities.getById(id) === entity) {
      return TIBET_PLACES.find((place) => id === place.id || id.startsWith(`${place.id}-pin`))?.id ?? null
    }
    return undefined
  }

  function updateImageryVisibility(): void {
    if (satellite) satellite.show = satelliteOnly || (active && !focusedSatellite)
    if (focusedSatellite) focusedSatellite.show = active
    scene.requestRender()
  }

  async function loadFocusedSatellite(): Promise<void> {
    if (!satelliteProvider || focusedSatellite || focusRequested) return
    focusRequested = true
    try {
      // fromUrl 已缓存源图，3D 模式复用现有离线影像，不另取一份瓦片。
      const image = await satelliteProvider.requestImage(0, 0, 0)
      if (!image || viewer.isDestroyed()) return
      // Cesium 的位图路径会为 WebGL 翻转 Y 轴，Canvas 合成先恢复为地图的北上方向。
      const sourceFlipped = typeof ImageBitmap !== 'undefined' && image instanceof ImageBitmap
      const tile = await createRegionFocusTexture(image, satelliteBounds, boundary.outline, colors['map-display-shade'], sourceFlipped)
      if (!tile || viewer.isDestroyed()) return
      const url = URL.createObjectURL(tile)
      try {
        const provider = await cesium.SingleTileImageryProvider.fromUrl(url, {
          rectangle: satelliteProvider.rectangle,
          credit: satelliteProvider.credit,
        })
        if (viewer.isDestroyed()) return
        focusedSatellite = viewer.imageryLayers.addImageryProvider(provider)
        updateImageryVisibility()
      } finally {
        URL.revokeObjectURL(url)
      }
    } catch {
      // 合成失败时，原图与地形仍可操作。
    } finally {
      focusRequested = false
    }
  }

  async function loadSatellite(): Promise<void> {
    if (satelliteProvider) {
      if (active) void loadFocusedSatellite()
      return
    }
    if (satelliteRequested) return
    satelliteRequested = true
    try {
      const imagery = await cesium.SingleTileImageryProvider.fromUrl('/basemaps/tibet-blue-marble.jpg', {
        rectangle: cesium.Rectangle.fromDegrees(satelliteBounds.west, satelliteBounds.south, satelliteBounds.east, satelliteBounds.north),
        credit: new cesium.Credit('NASA Blue Marble · GIBS'),
      })
      if (viewer.isDestroyed()) return
      satelliteProvider = imagery
      satellite = viewer.imageryLayers.addImageryProvider(imagery)
      satellite.contrast = 1.13
      satellite.saturation = 1.09
      updateImageryVisibility()
      if (active) void loadFocusedSatellite()
    } catch {
      // 若未部署区域影像，继续使用原有同源高程阴影。
      satelliteRequested = false
    }
  }

  function makeOutline(): void {
    decorated.entities.add({
      polyline: {
        positions: cesium.Cartesian3.fromDegreesArray(boundary.outline.flat()),
        width: 1.5, clampToGround: true, material: rimColor.withAlpha(0.8),
      },
    })
  }

  function addCountyLines(): void {
    if (!cesium.GroundPolylinePrimitive.isSupported(scene)) return
    countyLines = scene.groundPrimitives.add(new cesium.GroundPolylinePrimitive({
      geometryInstances: boundary.countyLines.map((line) => new cesium.GeometryInstance({
        geometry: new cesium.GroundPolylineGeometry({ positions: cesium.Cartesian3.fromDegreesArray(line.flat()), width: 1 }),
        attributes: { color: cesium.ColorGeometryInstanceAttribute.fromColor(rimColor.withAlpha(0.38)) },
      })),
      appearance: new cesium.PolylineColorAppearance(),
      classificationType: cesium.ClassificationType.TERRAIN,
      allowPicking: false,
    }))
  }

  function setDragMode(mode: MapDragMode): void {
    dragMode = mode
    applyDragMode()
  }

  function applyDragMode(): void {
    const orbit = active && dragMode === 'rotate'
    const left = cesium.CameraEventType.LEFT_DRAG
    controller.rotateEventTypes = orbit ? [] : originalRotate
    const tiltEvents = Array.isArray(originalTilt) ? originalTilt : originalTilt == null ? [] : [originalTilt]
    controller.tiltEventTypes = orbit ? [left, ...tiltEvents] : originalTilt
  }

  function setActive(enabled: boolean): void {
    if (enabled === active) return
    active = enabled
    if (enabled && !ready) {
      ready = true
      addPlaces()
      makeOutline()
      addCountyLines()
    }
    if (enabled) void loadSatellite()
    globe.depthTestAgainstTerrain = enabled && hasTerrain ? true : originalTerrainDepthTest
    if (enabled) viewer.creditDisplay.addStaticCredit(geometryCredit)
    else viewer.creditDisplay.removeStaticCredit(geometryCredit)
    if (scene.skyBox) scene.skyBox.show = !enabled
    decorated.show = enabled
    selected.show = enabled
    if (countyLines) countyLines.show = enabled && detailVisible
    applyDragMode()
    updateImageryVisibility()
  }

  function setSatelliteOnly(enabled: boolean): void {
    if (enabled === satelliteOnly) return
    satelliteOnly = enabled
    if (enabled) void loadSatellite()
    updateImageryVisibility()
  }

  function placeOffset(compact: boolean): InstanceType<typeof cesium.Cartesian2> {
    return new cesium.Cartesian2(0, compact ? -40 : -14)
  }

  function select(place: TibetPlace | null): void {
    selected.entities.removeAll()
    placeDisplay = undefined
    if (place) {
      const { lon, lat } = place.lonlat
      const position = cesium.Cartesian3.fromDegrees(lon, lat)
      const selectionId = `${place.id}-pin`
      const ground = cesium.HeightReference.CLAMP_TO_GROUND
      selected.entities.add({
        position,
        ellipse: {
          semiMajorAxis: 26_000, semiMinorAxis: 26_000,
          material: markerColor.withAlpha(0.18), classificationType: cesium.ClassificationType.TERRAIN,
        },
      })
      selected.entities.add({
        position, id: `${selectionId}-base`,
        point: { pixelSize: 10, color: markerColor, outlineColor: markerColor.withAlpha(0.48), outlineWidth: 4, heightReference: ground },
      })
      for (const radius of [18_000, 31_000]) {
        const positions: number[] = []
        for (let index = 0; index <= 48; index++) {
          const radians = index / 48 * Math.PI * 2
          positions.push(lon + Math.cos(radians) * radius / (111_200 * Math.cos(cesium.Math.toRadians(lat))),
            lat + Math.sin(radians) * radius / 111_200)
        }
        selected.entities.add({
          id: `${selectionId}-ring-${radius}`,
          polyline: {
            positions: cesium.Cartesian3.fromDegreesArray(positions),
            clampToGround: true, width: 1, material: markerColor.withAlpha(0.64),
          },
        })
      }
      placeDisplay = selected.entities.add({
        id: selectionId,
        position,
        billboard: {
          image: placeCard(place.label), width: 148, height: 50,
          verticalOrigin: cesium.VerticalOrigin.BOTTOM,
          pixelOffset: placeOffset(scene.canvas.clientWidth < 520),
          heightReference: ground,
          disableDepthTestDistance: Number.POSITIVE_INFINITY,
        },
      })
      placeDisplay.show = detailVisible
    }
    scene.requestRender()
  }

  function placeCard(label: string): HTMLCanvasElement {
    const canvas = document.createElement('canvas')
    canvas.width = 296
    canvas.height = 100
    const context = canvas.getContext('2d')!
    context.scale(2, 2)
    context.fillStyle = colors['map-display-panel']
    context.strokeStyle = colors['map-display-line']
    context.beginPath()
    context.roundRect(1.5, 1.5, 145, 47, 7)
    context.fill()
    context.stroke()
    context.textAlign = 'center'
    context.fillStyle = colors['terrain-ink']
    context.font = '600 14px "Microsoft YaHei", sans-serif'
    context.fillText(`${label} · 行政区划`, 74, 21)
    context.fillStyle = colors['map-display-marker']
    context.font = '500 11px "Microsoft YaHei", sans-serif'
    context.fillText('查看要素详情 ›', 74, 38)
    return canvas
  }

  function update(): void {
    if (!active) return
    const compact = scene.canvas.clientWidth < 520
    if (compact !== smallViewport) {
      smallViewport = compact
      if (placeDisplay?.billboard) placeDisplay.billboard.pixelOffset = new cesium.ConstantProperty(placeOffset(compact))
      for (const place of TIBET_PLACES.slice(3)) {
        const marker = decorated.entities.getById(place.id)
        if (marker?.label) marker.label.show = new cesium.ConstantProperty(!compact)
      }
    }
    const heading = Math.round(cesium.Math.toDegrees(viewer.camera.heading)) % 360
    if (heading !== north) {
      north = heading
      onHeading?.(heading)
    }
    const next = viewer.camera.positionCartographic.height > 65_000
    if (next !== detailVisible) {
      detailVisible = next
      if (countyLines) countyLines.show = next
      if (placeDisplay) placeDisplay.show = next
    }
  }

  return { setActive, setDragMode, setSatelliteOnly, select, update, pickId }
}

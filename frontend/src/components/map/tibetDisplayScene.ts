import type { ImageryLayer, Material, PrimitiveCollection, Viewer } from 'cesium'
import { colorSlots } from '@/theme/tokens'
import boundary from './tibet-display-boundary.json'
import { TIBET_PLACES, type TibetPlace } from './tibetDisplay'

export type MapDragMode = 'pan' | 'rotate'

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
  const cyan = cesium.Color.fromCssColorString(colors['terrain-accent'])
  const rimColor = cesium.Color.fromCssColorString(colors['map-display-rim'])
  const ink = cesium.Color.fromCssColorString(colors['map-display-mid'])
  const supportsCutout = cesium.ClippingPolygonCollection.isSupported(scene)
  const outline = boundary.outline.slice(0, -1)
  const groundPositions = cesium.Cartesian3.fromDegreesArray(outline.flat())
  let active = false
  let ready = false
  let satelliteOnly = false
  let detailVisible = false
  let terrainEdges: ReturnType<typeof cesium.Cartographic.fromDegrees>[] | undefined
  let reliefEdge: PrimitiveCollection | undefined
  let rimMaterial: Material | undefined
  let edge: ReturnType<typeof decorated.entities.add> | undefined
  let countyLines: InstanceType<typeof cesium.GroundPolylinePrimitive> | undefined
  let clipping: InstanceType<typeof cesium.ClippingPolygonCollection> | undefined
  let placeDisplay: ReturnType<typeof selected.entities.getById>
  let north = -1
  let dragMode: MapDragMode = 'pan'
  let satellite: ImageryLayer | undefined
  let satelliteRequested = false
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
        point: { pixelSize: 8, color: cyan, outlineWidth: 2, outlineColor: ink, heightReference: cesium.HeightReference.CLAMP_TO_GROUND },
        label: {
          text: place.label, font: '600 15px "Microsoft YaHei", sans-serif', fillColor: cesium.Color.WHITE,
          style: cesium.LabelStyle.FILL_AND_OUTLINE, outlineColor: ink, outlineWidth: 4,
          horizontalOrigin: cesium.HorizontalOrigin.LEFT, pixelOffset: new cesium.Cartesian2(9, 0),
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

  async function loadSatellite(): Promise<void> {
    if (satelliteRequested) return
    satelliteRequested = true
    try {
      const imagery = await cesium.SingleTileImageryProvider.fromUrl('/basemaps/tibet-blue-marble.jpg', {
        rectangle: cesium.Rectangle.fromDegrees(77.5, 26.5, 100, 37),
        credit: new cesium.Credit('NASA Blue Marble · GIBS'),
      })
      if (viewer.isDestroyed()) return
      satellite = viewer.imageryLayers.addImageryProvider(imagery)
      satellite.show = active || satelliteOnly
      satellite.contrast = 1.13
      satellite.saturation = 1.09
      viewer.imageryLayers.raiseToTop(satellite)
      scene.requestRender()
    } catch {
      // 若未部署区域影像，继续使用原有同源高程阴影。
      satelliteRequested = false
    }
  }

  function makeOutline(): void {
    const closed = [...outline, outline[0]]
    const samples = closed.map(([lon, lat]) => cesium.Cartographic.fromDegrees(lon, lat))
    const positions = cesium.Cartesian3.fromDegreesArray(closed.flat())
    edge = decorated.entities.add({
      polyline: {
        positions, width: 3, clampToGround: true,
        material: rimColor.withAlpha(0.92),
      },
    })
    if (!supportsCutout || !hasTerrain) return
    let retries = 0
    const load = async () => {
      const heights = await cesium.sampleTerrain(viewer.terrainProvider, 6, samples)
      if (viewer.isDestroyed()) return
      if (!heights.some((point) => Number.isFinite(point.height))) {
        if (retries++ === 0) void load().catch(() => {})
        return
      }
      terrainEdges = heights
      drawWall()
    }
    void load().catch(() => {})
  }

  function drawWall(): void {
    if (!terrainEdges || reliefEdge || !active) return
    const heights = terrainEdges.map((point) => Number.isFinite(point.height) ? point.height : globe.getHeight(point) ?? 0)
    const top = terrainEdges.map((point, index) =>
      cesium.Cartesian3.fromRadians(point.longitude, point.latitude, heights[index] + 900),
    )
    const structure = new cesium.PrimitiveCollection()
    scene.primitives.add(structure)
    reliefEdge = structure
    structure.add(new cesium.Primitive({
      geometryInstances: new cesium.GeometryInstance({
        geometry: new cesium.WallGeometry({
          // The source ring is clockwise. Reverse it so only the outside face is lit.
          positions: [...top].reverse(),
          minimumHeights: heights.map(() => -60_000),
          vertexFormat: cesium.MaterialAppearance.MaterialSupport.TEXTURED.vertexFormat,
        }),
      }),
      appearance: new cesium.MaterialAppearance({
        materialSupport: cesium.MaterialAppearance.MaterialSupport.TEXTURED,
        flat: true,
        closed: true,
        translucent: false,
        material: new cesium.Material({
          fabric: {
            uniforms: {
              base: ink,
              wall: cesium.Color.fromCssColorString(colors['map-display-wall']),
              lit: cesium.Color.fromCssColorString(colors['map-display-wall-light']),
            },
            source: `
              czm_material czm_getMaterial(czm_materialInput surface) {
                czm_material material = czm_getDefaultMaterial(surface);
                float height = surface.st.t;
                float rim = pow(height, 6.5);
                float angle = 0.74 + 0.26 * abs(surface.normalEC.x);
                vec3 body = mix(base.rgb, wall.rgb, smoothstep(0.02, 0.72, height));
                material.diffuse = mix(body, lit.rgb, rim * 0.86) * angle;
                return material;
              }
            `,
          },
        }),
      }),
      allowPicking: false,
    }))
    rimMaterial = new cesium.Material({
      fabric: {
        uniforms: { rimColor, coreColor: cyan, haloWidth: scene.canvas.clientWidth < 520 ? 0.65 : 1.0 },
        source: `
          czm_material czm_getMaterial(czm_materialInput surface) {
            czm_material material = czm_getDefaultMaterial(surface);
            float edge = abs(surface.st.t * 2.0 - 1.0);
            float core = 1.0 - smoothstep(0.06, 0.19, edge);
            float halo = pow(1.0 - smoothstep(0.0, haloWidth, edge), 2.3);
            material.emission = mix(rimColor.rgb, coreColor.rgb, core);
            material.alpha = max(core, halo * 0.43);
            return material;
          }
        `,
      },
    })
    structure.add(new cesium.Primitive({
      geometryInstances: new cesium.GeometryInstance({
        geometry: new cesium.PolylineGeometry({
          positions: top,
          width: 17,
          vertexFormat: cesium.PolylineMaterialAppearance.VERTEX_FORMAT,
        }),
      }),
      appearance: new cesium.PolylineMaterialAppearance({ material: rimMaterial }),
      allowPicking: false,
    }))
    if (edge) decorated.entities.remove(edge)
    edge = undefined
    scene.requestRender()
  }

  function addCountyLines(): void {
    if (!cesium.GroundPolylinePrimitive.isSupported(scene)) return
    countyLines = scene.groundPrimitives.add(new cesium.GroundPolylinePrimitive({
      geometryInstances: boundary.countyLines.map((line) => new cesium.GeometryInstance({
        geometry: new cesium.GroundPolylineGeometry({ positions: cesium.Cartesian3.fromDegreesArray(line.flat()), width: 1.4 }),
        attributes: { color: cesium.ColorGeometryInstanceAttribute.fromColor(cyan.withAlpha(0.52)) },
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
      void loadSatellite()
    }
    if (supportsCutout && enabled && !clipping) {
      clipping = new cesium.ClippingPolygonCollection({
        inverse: true, polygons: [new cesium.ClippingPolygon({ positions: groundPositions })],
      })
      globe.clippingPolygons = clipping
    }
    if (clipping) clipping.enabled = enabled
    globe.depthTestAgainstTerrain = enabled && supportsCutout && hasTerrain ? true : originalTerrainDepthTest
    if (satellite) satellite.show = enabled || satelliteOnly
    if (enabled) viewer.creditDisplay.addStaticCredit(geometryCredit)
    else viewer.creditDisplay.removeStaticCredit(geometryCredit)
    if (scene.skyBox) scene.skyBox.show = !enabled
    decorated.show = enabled
    selected.show = enabled
    if (reliefEdge) reliefEdge.show = enabled
    if (countyLines) countyLines.show = enabled && detailVisible
    if (enabled) drawWall()
    applyDragMode()
    scene.requestRender()
  }

  function setSatelliteOnly(enabled: boolean): void {
    if (enabled === satelliteOnly) return
    satelliteOnly = enabled
    if (enabled) void loadSatellite()
    if (satellite) satellite.show = active || enabled
    scene.requestRender()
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
          material: cyan.withAlpha(0.32), classificationType: cesium.ClassificationType.TERRAIN,
        },
      })
      selected.entities.add({
        position, id: `${selectionId}-base`,
        point: { pixelSize: 15, color: cyan, outlineColor: cyan.withAlpha(0.36), outlineWidth: 9, heightReference: ground },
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
            clampToGround: true, width: 2, material: cyan.withAlpha(0.72),
          },
        })
      }
      placeDisplay = selected.entities.add({
        id: selectionId,
        position: cesium.Cartesian3.fromDegrees(lon, lat, 53_000),
        billboard: {
          image: placeCard(place.label), width: 166, height: 60,
          verticalOrigin: cesium.VerticalOrigin.BOTTOM,
          disableDepthTestDistance: Number.POSITIVE_INFINITY,
        },
        polyline: {
          positions: cesium.Cartesian3.fromDegreesArrayHeights([lon, lat, 5500, lon, lat, 53_000]),
          width: 4, material: new cesium.PolylineGlowMaterialProperty({ color: cyan, glowPower: 0.25 }),
        },
      })
      placeDisplay.show = detailVisible
    }
    scene.requestRender()
  }

  function placeCard(label: string): HTMLCanvasElement {
    const canvas = document.createElement('canvas')
    canvas.width = 332
    canvas.height = 120
    const context = canvas.getContext('2d')!
    context.scale(2, 2)
    const fill = context.createLinearGradient(0, 4, 0, 55)
    fill.addColorStop(0, colors['map-display-pin'])
    fill.addColorStop(1, colors['map-display-mid'])
    context.fillStyle = fill
    context.strokeStyle = colors['terrain-accent']
    context.shadowColor = cyan.withAlpha(0.50).toCssColorString()
    context.shadowBlur = 8
    context.beginPath()
    context.roundRect(4, 3, 158, 54, 9)
    context.fill()
    context.stroke()
    context.shadowBlur = 0
    context.textAlign = 'center'
    context.fillStyle = colors['terrain-ink']
    context.font = '600 14px "Microsoft YaHei", sans-serif'
    context.fillText(`${label} · 行政区划`, 83, 24)
    context.fillStyle = colors['terrain-accent']
    context.font = '600 12px "Microsoft YaHei", sans-serif'
    context.fillText('查看要素详情 ›', 83, 43)
    return canvas
  }

  function update(): void {
    if (!active) return
    const compact = scene.canvas.clientWidth < 520
    if (compact !== smallViewport) {
      smallViewport = compact
      if (rimMaterial) rimMaterial.uniforms.haloWidth = compact ? 0.65 : 1.0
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

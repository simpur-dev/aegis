import type { BBox } from './entities'

type Raster = CanvasImageSource & { width: number; height: number }

/** 同一幅地理坐标影像做两种呈现，图层仍随地形一起平移、旋转和缩放。 */
export function createRegionFocusTexture(
  image: Raster,
  { west, south, east, north }: BBox,
  outline: readonly (readonly number[])[],
  shade: string,
  sourceFlipped: boolean,
): Promise<Blob | null> {
  const { width, height } = image
  const canvas = document.createElement('canvas')
  const foreground = document.createElement('canvas')
  canvas.width = foreground.width = width
  canvas.height = foreground.height = height
  const context = canvas.getContext('2d')
  const focus = foreground.getContext('2d')
  if (!context || !focus) return Promise.resolve(null)

  function drawSource(target: CanvasRenderingContext2D): void {
    target.save()
    if (sourceFlipped) target.setTransform(1, 0, 0, -1, 0, height)
    target.drawImage(image, 0, 0)
    target.restore()
  }

  context.filter = 'blur(6px) saturate(48%) brightness(65%)'
  drawSource(context)
  context.filter = 'none'
  context.globalCompositeOperation = 'source-atop'
  context.fillStyle = shade
  context.fillRect(0, 0, width, height)

  // 区域影像的覆盖边缘淡入下面的世界底图，避免出现一圈经纬度直线。
  context.globalCompositeOperation = 'destination-in'
  const edgePixels = 104
  for (const [x, y] of [[width, 0], [0, height]]) {
    const fade = context.createLinearGradient(0, 0, x, y)
    const edge = Math.min(0.25, edgePixels / (x || y))
    fade.addColorStop(0, 'transparent')
    fade.addColorStop(edge, 'black')
    fade.addColorStop(1 - edge, 'black')
    fade.addColorStop(1, 'transparent')
    context.fillStyle = fade
    context.fillRect(0, 0, width, height)
  }

  const region = new Path2D()
  for (const [index, [lon, lat]] of outline.entries()) {
    const x = width * (lon - west) / (east - west)
    const y = height * (north - lat) / (north - south)
    if (index === 0) region.moveTo(x, y)
    else region.lineTo(x, y)
  }
  region.closePath()
  drawSource(focus)
  focus.globalCompositeOperation = 'destination-in'
  focus.filter = 'blur(5px)'
  focus.fill(region)
  context.globalCompositeOperation = 'source-over'
  context.drawImage(foreground, 0, 0)

  return new Promise((resolve) => canvas.toBlob(resolve, 'image/webp', 0.94))
}

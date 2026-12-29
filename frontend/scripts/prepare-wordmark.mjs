// One-off responsive exports of the approved wordmark. Keep the master unchanged.
// Run after replacing the master with "npm run prepare:wordmark" (Playwright Chromium).
import { readFile, writeFile } from 'node:fs/promises'
import { chromium } from '@playwright/test'

const asset = name => new URL('../public/' + name, import.meta.url)
const master = await readFile(asset('aegis-wordmark.png'))
const browser = await chromium.launch()
try {
  const page = await browser.newPage()
  const variants = await page.evaluate(async src => {
    const img = new Image()
    img.src = src
    await img.decode()
    const base = document.createElement('canvas')
    base.width = img.naturalWidth
    base.height = img.naturalHeight
    const ctx = base.getContext('2d')
    // Apply the existing header's monochrome treatment before downsampling.
    ctx.filter = 'grayscale(1) contrast(6)'
    ctx.drawImage(img, 0, 0)
    const pixels = ctx.getImageData(0, 0, base.width, base.height)
    const rgba = pixels.data
    for (let i = 0; i < rgba.length; i += 4) {
      rgba[i + 3] = rgba[i] * rgba[i + 3] / 255
      rgba[i] = rgba[i + 1] = rgba[i + 2] = 255
    }
    ctx.putImageData(pixels, 0, 0)
    return [1, 2, 3].map(density => {
      const out = document.createElement('canvas')
      out.width = 144 * density
      out.height = 48 * density
      const c = out.getContext('2d')
      c.imageSmoothingQuality = 'high'
      c.drawImage(base, 0, 0, out.width, out.height)
      return { density, data: out.toDataURL('image/png').split(',')[1] }
    })
  }, 'data:image/png;base64,' + master.toString('base64'))
  for (const { density, data } of variants) {
    const bytes = Buffer.from(data, 'base64')
    const name = 'aegis-wordmark-' + density + 'x.png'
    await writeFile(asset(name), bytes)
    console.log(name, bytes.byteLength)
  }
} finally {
  await browser.close()
}

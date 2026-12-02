import { expect, test } from '@playwright/test'
import { pngPixelStats } from './pngStats'

test.skip(process.env.AEGIS_ATAMI_E2E !== '1', '需要运行已发布真实三维产物的后端')

test('Atami published model, exact version receipt and mobile controls', async ({ page, request }, testInfo) => {
  const manifestResponse = await request.get('/api/v1/map/cases/atami-izusan')
  expect(manifestResponse.ok()).toBe(true)
  const manifest = await manifestResponse.json()
  expect(manifest.status).toBe('ready')
  const casePath = '/map/cases/atami-izusan?version=' + manifest.version

  await page.setViewportSize({ width: 1440, height: 900 })
  const initialMeshes = new Map<string, number>()
  page.on('response', (response) => {
    if (response.url().includes('/after/') && response.url().endsWith('.glb')) {
      initialMeshes.set(response.url(), Number(response.headers()['content-length'] ?? 0))
    }
  })
  await page.goto(casePath)
  const canvas = page.getByTestId('atami-canvas').locator('canvas')
  const sceneStatus = page.getByTestId('atami-scene-status')
  await expect(sceneStatus).toHaveText('三维已就绪', { timeout: 90_000 })
  await expect(canvas).toHaveCount(1)
  if (manifest.context) {
    await expect(page.getByLabel('地形图例')).toContainText('参考地形')
  }
  await page.screenshot({ path: testInfo.outputPath('atami-desktop-1440x900.png') })
  if (manifest.context) {
    const { width, height } = (await canvas.boundingBox())!
    const reading = page.getByTestId('atami-reading')
    for (const [x, y] of [[0.2, 0.35], [0.8, 0.35], [0.2, 0.7], [0.75, 0.7]]) {
      await canvas.click({ position: { x: width * x, y: height * y } })
      if ((await reading.textContent())?.includes('仅有参考地形')) break
    }
    await expect(reading).toContainText('仅有参考地形')
  }
  const scenePixels = pngPixelStats(await canvas.screenshot())
  expect(scenePixels.nearWhiteShare).toBeLessThan(0.04)
  expect(scenePixels.distinctColors).toBeGreaterThan(200)
  expect(initialMeshes.size).toBeGreaterThan(0)
  expect([...initialMeshes.values()].reduce((total, bytes) => total + bytes, 0)).toBeLessThan(3 * 1024 * 1024)

  const original = await canvas.elementHandle()
  await page.getByTestId('atami-epoch-picker').getByRole('button', { name: '灾前' }).click()
  await expect(sceneStatus).toHaveText('三维已就绪', { timeout: 90_000 })
  await page.screenshot({ path: testInfo.outputPath('atami-before-1440x900.png') })
  await page.getByTestId('atami-epoch-picker').getByRole('button', { name: '高程变化' }).click()
  await expect(sceneStatus).toHaveText('三维已就绪', { timeout: 90_000 })
  expect(await canvas.evaluate((current, previous) => current === previous, original)).toBe(true)
  await expect(page).toHaveURL(/epoch=difference/)
  await page.screenshot({ path: testInfo.outputPath('atami-difference-1440x900.png') })

  await page.getByRole('button', { name: '滑塌源头' }).click()
  await expect(page).toHaveURL(/camera=source/)
  const bounds = await canvas.boundingBox()
  expect(bounds).not.toBeNull()
  if (!bounds) throw new Error('没有可取样的画布')
  const reading = page.getByTestId('atami-reading')
  await expect(async () => {
    await canvas.click({ position: { x: bounds.width / 2, y: bounds.height / 2 } })
    await expect(reading).toContainText('1 m 格网', { timeout: 1_000 })
  }).toPass({ timeout: 15_000 })
  await expect(reading).toContainText('高程变化')
  await expect(reading).toContainText(/-?\d+\.\d+ m/)

  const profile = page.getByTestId('atami-profile-range')
  await profile.focus()
  await profile.press('End')
  expect(await profile.getAttribute('aria-valuetext')).not.toBe('0 米')
  const rain = page.getByTestId('atami-rain-range')
  await rain.focus()
  await rain.press('Home')
  const rainStart = await rain.getAttribute('aria-valuetext')
  await page.getByRole('button', { name: '跳到事件所在小时' }).click()
  expect(await rain.getAttribute('aria-valuetext')).not.toBe(rainStart)

  await page.getByTestId('atami-receipt-link').click()
  await expect(page).toHaveURL(new RegExp('version=' + manifest.version))
  const receipt = page.getByTestId('scene-receipt')
  await expect(receipt).toContainText(manifest.version)
  await expect(receipt).toContainText(/laspy|numpy/i)
  await page.screenshot({ path: testInfo.outputPath('atami-source-receipt-1440x900.png') })

  await page.setViewportSize({ width: 390, height: 844 })
  await page.goto(casePath)
  await expect(sceneStatus).toHaveText('三维已就绪', { timeout: 90_000 })
  await expect(canvas).toHaveCount(1)
  expect(await page.evaluate(() => document.documentElement.scrollWidth)).toBeLessThanOrEqual(391)
  await page.screenshot({ path: testInfo.outputPath('atami-mobile-390x844.png') })

  await page.goto(casePath + '&epoch=before&camera=channel&rain=' + encodeURIComponent(manifest.rain.samples[0].at))
  await expect(sceneStatus).toHaveText('三维已就绪', { timeout: 90_000 })
  await expect(page.getByTestId('atami-epoch-picker').getByRole('button', { name: '灾前' })).toHaveAttribute('aria-pressed', 'true')
  await expect(page.getByRole('button', { name: '沟道近景' })).toHaveAttribute('aria-pressed', 'true')
  await expect(page.getByTestId('atami-rain-range')).toHaveAttribute('aria-valuetext', rainStart!)

  await page.goto('/map/cases/atami-izusan?version=missing-version-test')
  await expect(page.getByRole('button', { name: '重新读取' })).toBeVisible()
  await expect(page.getByRole('link', { name: '打开当前发布版' })).toBeVisible()
})

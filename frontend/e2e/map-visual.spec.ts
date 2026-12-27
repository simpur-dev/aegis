/**
 * 视觉烟雾门禁：在真浏览器（本机 chromium + SwiftShader）里打开构建好的一张图，
 * 用**画面、网络与场景状态**三路互相印证"地形与影像真的出来了"。
 *
 * 为什么三路都要：上一轮影像矩形越界把渲染循环打死（`undefined.x`）时，单元与集成用例全绿——
 * 因为替身不解码、无头也不能建网格。只看截图也不行：GL 上下文丢了会整片黑，而场景 API 里的
 * 高程与瓦计数却一切正常。反过来只看场景 API 也不行：生产包里类名被压缩（实测
 * `terrainProvider.constructor.name === 'hd'`），"是不是我们那个 provider"只能靠行为证明。
 * 所以三条各自管一段：画面管"看得见"，网络管"字节是真的"，场景管"高程是这块地形的"。
 *
 * 跑的是构建产物（`npm run build` → `vite preview`），场景状态走 `?mapDebug` 显式挂出的只读句柄
 * （见 src/components/map/debugHandle.ts）。断言只用 Cesium 公开 API；
 * `_surface._tilesToRender` 这类私有字段只打印作现场取证，不参与判定。
 */

import { writeFile } from 'node:fs/promises'
import { join } from 'node:path'

import { expect, test, type Page } from '@playwright/test'

import { pngPixelStats } from './pngStats'

/** 现场图留这一张（目录已 gitignore）：数值断言之外的取景判断要靠它能被复核。 */
const ARTIFACT_PATH = join('test-results', 'e2e', 'map-canvas.png')

/**
 * 采样点刻意取瓦内部、离瓦边至少 3 个格点。原因不是猜的：Cesium 给 quantized-mesh 算的裙边是
 * `getLevelMaximumGeometricError(level) * 5`，我们这种只烘到 maxzoom 2 的粗金字塔里 L2 误差还有
 * 19 km，裙边就深达 96 km；实测贴边样本取回 -7638 m，而那张瓦自己的高度界是 [-8, 0]。
 * 那是引擎的裙边而不是我们的字节，所以门禁采 interior 点。
 */
const PLATEAU = { lon: 85.0, lat: 31.0 }
const LOW_INTERIOR = { lon: 60.0, lat: -20.0 }

const MAP_ROUTE = '/map?view=tibet&basemap=offline&mapDebug=1'
const CESIUM_ERROR_PANEL = '.cesium-widget-errorPanel'
const MAP_CANVAS = '.cesium-widget canvas'
/** 真正被当作数据消费的资产：地形瓦与 PMTiles 归档。它们被兜底页顶掉就是故障。 */
const DATA_PATH = /\/terrain(?:-real)?\/|\.pmtiles(\?|$)/i
/** 只是候选地址的探针（XYZ 模板、可选静态矢量文件）：回兜底页是预期，决策逻辑正靠此判死。 */
const PROBE_PATH = /\/basemaps\//i

test('吉隆同期 ERA5：剖面独立操作，读数可追到 Python 回执', async ({ page }) => {
  await page.emulateMedia({ reducedMotion: 'reduce' })
  await page.route('**/api/v1/map/rain/case/gyirong', async (route) => {
    const response = await route.fetch()
    const archive = await response.json()
    archive.imerg = { status: 'unavailable', product: null, reason: '同期格网暂不可用。' }
    await route.fulfill({ response, json: archive })
  })
  await page.goto('/map?view=gyirong&basemap=offline&mode=case')
  const weather = page.locator('#map-weather')
  const timeline = page.getByTestId('rain-replay')
  await expect(weather).toContainText('Open-Meteo ERA5')
  await expect(weather.getByRole('button', { name: '双时刻对照' })).toBeDisabled()
  await timeline.getByRole('button', { name: '事件 08-26 10:30' }).click()
  await expect(weather).toContainText('10:00 – 11:00')
  await weather.getByRole('button', { name: '高程剖面', exact: true }).click()
  await page.getByTestId('map-profile').getByRole('slider').fill('30', { timeout: 20_000 })
  await timeline.getByRole('slider').fill('85')
  await expect(page.getByTestId('map-profile-reading')).toBeVisible()
  await weather.getByTestId('rain-processing-link').click()
  await expect(page.getByTestId('file-receipt')).toContainText('120/120')
  await expect(page.getByTestId('file-receipt')).toContainText('datetime.fromisoformat')
})

test('吉隆对照深链：两侧雨量共用一个 Cesium 画布', async ({ page }) => {
  await page.setViewportSize({ width: 1440, height: 900 })
  await page.emulateMedia({ reducedMotion: 'reduce' })
  await page.goto('/map?view=gyirong&basemap=offline&mode=daily&at=2024-09-30&compare=2024-09-28&mapDebug')
  await expect(page.locator(MAP_CANVAS)).toHaveCount(1)
  await page.getByRole('slider', { name: '左右对照分界' }).fill('36')
  const sides = () => page.evaluate(() => {
    const viewer = (window as any).__aegisMap?.viewer
    if (!viewer) return []
    return Array.from({ length: viewer.imageryLayers.length }, (_, i) => viewer.imageryLayers.get(i).splitDirection)
      .filter((direction) => direction !== 0).sort()
  })
  await expect.poll(sides, { timeout: 20_000 }).toEqual([-1, 1])
  await expect.poll(() => page.evaluate(() => (window as any).__aegisMap?.viewer.scene.splitPosition)).toBe(0.36)
  await expect(page.locator('.map-floatbar__hero')).toContainText('精细地形', { timeout: 20_000 })
  await page.mouse.click(670, 380)
  await expect(page.getByTestId('rain-cell-detail')).toContainText('左侧')
  await page.getByRole('button', { name: '退出对照' }).click()
  await expect.poll(sides).toEqual([])
})

interface AssetResponse {
  readonly url: string
  readonly status: number
  readonly contentType: string
  /** 取不到体（例如已被浏览器回收）时为 null；判定只统计拿得到的那些。 */
  readonly body: Buffer | null
}

/** 兜底页的判据看**字节**而不是响应头：vite 给 .terrain 回的 content-type 实测是空，而兜底页永远以 doctype/`<html` 开头。 */
function looksLikeHtml(body: Buffer): boolean {
  const head = body.subarray(0, 512).toString('latin1').trimStart().toLowerCase()
  return head.startsWith('<!doctype html') || head.startsWith('<html')
}

interface SceneFacts {
  readonly handlePresent: boolean
  readonly tilesLoaded: boolean
  readonly renderedTileCount: number
  readonly renderedLevels: number[]
  readonly imageryLayerCount: number
  readonly cameraHeightMeters: number | null
  readonly heightAtPlateau: number | null
  readonly heightAtLowInterior: number | null
}

interface PendingResponse {
  readonly meta: Omit<AssetResponse, 'body'>
  readonly body: Promise<Buffer | null>
}

let dataResponses: PendingResponse[] = []
let probeResponses: PendingResponse[] = []
let requestUrls: string[] = []
let pageErrors: string[] = []
let consoleErrors: string[] = []

test.beforeEach(async ({ page }) => {
  dataResponses = []
  probeResponses = []
  requestUrls = []
  pageErrors = []
  consoleErrors = []
  // 每个请求都记一条 URL：下面那条"一张图不出网"的断言靠的就是它，
  // 而 Cesium 想偷偷去要 Ion 令牌只会多出一个外部主机名。
  page.on('request', (request) => requestUrls.push(request.url()))
  page.on('response', (response) => {
    const url = response.url()
    const isData = DATA_PATH.test(url)
    if (!isData && !PROBE_PATH.test(url)) return
    const meta = { url, status: response.status(), contentType: response.headers()['content-type'] ?? '' }
    // 响应体必须在到达这一刻就取：过一会儿再取，CDP 会报
    // `Protocol error (Network.getResponseBody): No data found for resource with given identifier`（实测）。
    const body = response.body().catch(() => null)
    if (isData) dataResponses.push({ meta, body })
    else probeResponses.push({ meta, body })
  })
  page.on('pageerror', (error) => pageErrors.push(String(error?.message ?? error)))
  page.on('console', (message) => {
    if (message.type() === 'error') consoleErrors.push(message.text())
  })

  // 即使开发环境另外烘过 OSM 瓦片，也覆盖新克隆仅用仓库自带影像的路径。
  await page.route(/\/basemaps\/\d+\/\d+\/\d+\.png(?:\?|$)/, (route) => route.fulfill({ status: 404, body: '' }))
  await page.goto(MAP_ROUTE, { waitUntil: 'domcontentloaded' })
  await expect(page.locator(MAP_CANVAS)).toBeVisible({ timeout: 60_000 })
})

async function inspect(responses: readonly PendingResponse[]): Promise<AssetResponse[]> {
  return Promise.all(
    responses.map(async (entry) => ({ ...entry.meta, body: await entry.body })),
  )
}

test('离线前提：一张图的请求全留在本机源上（不打 Cesium Ion 与任何外部主机）', async ({ page }) => {
  await settle(page, { waitForTerrain: true })
  const origin = new URL(page.url()).origin
  const httpUrls = requestUrls.filter((url) => url.startsWith('http'))
  const foreign = [...new Set(httpUrls.map((url) => new URL(url).origin))].filter((other) => other !== origin)
  // 断言而不是"看一眼控制台"：REPORT 里那句"请求主机只有 localhost"此前只是观察记录，
  // 谁哪天挂了个 Ion 令牌或 CDN 底图，界面照样好看，弱网离线这条口径却已经假了。
  expect(httpUrls.length, '一个请求都没抓到：采集挂了，这条断言会空转').toBeGreaterThan(0)
  expect(foreign, `一张图打到了本机源之外：${foreign.join(', ')}`).toEqual([])
  console.log(
    `[视觉门禁] 离线检查：源=${origin}，http 请求 ${httpUrls.length} 条，` +
      `主机集合=${[...new Set(httpUrls.map((url) => new URL(url).hostname))].sort().join(',')}`,
  )
})

test('画布真的出画：没有渲染错误框，截图也不是单一平色', async ({ page }) => {
  // 等地形进场景再截图：不然拍到的是"只挂了椭球面"的中间态，取景判断就没有意义。
  await settle(page, { waitForTerrain: true })

  await expect(page.locator(CESIUM_ERROR_PANEL)).toHaveCount(0)
  const shot = await page.locator(MAP_CANVAS).screenshot()
  // 留一张现场图：门禁给的是数，判"取景对不对"还得看图，而图不在断言里就没人能复核。
  await writeFile(ARTIFACT_PATH, shot)
  const stats = pngPixelStats(shot)
  console.log(
    `[视觉门禁] 画布 ${stats.width}×${stats.height}，取样 ${stats.samples} 像素，颜色 ${stats.distinctColors} 种，` +
      `主色占 ${(stats.dominantShare * 100).toFixed(1)}%，高原山体阴影（橄榄色）占 ${(stats.oliveShare * 100).toFixed(2)}%，` +
      `亮度 ${stats.darkestLuminance.toFixed(1)}..${stats.brightestLuminance.toFixed(1)}`,
  )

  // 主色几乎占满就是"整片一个色"：既覆盖渲染崩溃后的黑屏，也覆盖 GL 上下文丢了但场景 API 正常的情况。
  expect(stats.samples).toBeGreaterThan(10_000)
  expect(stats.dominantShare, `画布几乎是单一颜色：${JSON.stringify(stats)}`).toBeLessThan(0.98)
  expect(stats.distinctColors).toBeGreaterThan(8)
  expect(stats.brightestLuminance - stats.darkestLuminance).toBeGreaterThan(20)
  // 高原的山体阴影必须在画面上看得见：合成底图把起伏烘成暗橄榄色，低海拔则是浅米色。
  // 只判"有没有这种颜色"，不判它出现在哪个像素——位置属于取景观感，不是链路事实。
  expect(stats.oliveShare, `画面里没有高原起伏的着色：${JSON.stringify(stats)}`).toBeGreaterThan(0.001)
})

test('被当数据消费的资产都是 2xx 且是真字节；探针那一路判死之后仍留下了可用图层', async ({ page }) => {
  const facts = await settle(page)
  const consumed = await inspect(dataResponses)
  const probes = await inspect(probeResponses)
  const terrainTiles = consumed.filter((entry) => /\/terrain-real\/\d+\/\d+\/\d+\.terrain/.test(entry.url))
  console.log(
    `[视觉门禁] 消费型资源 ${consumed.length} 次（地形瓦 ${terrainTiles.length}，字节 ` +
      `${terrainTiles.map((entry) => entry.body?.length ?? -1).join('/')}），探针型 ${probes.length} 次；场景=${JSON.stringify(facts)}`,
  )

  expect(terrainTiles.length, '一次地形瓦请求都没发生：layer.json 或瓦路径没挂上').toBeGreaterThan(0)
  const failed = consumed.filter((entry) => entry.status < 200 || entry.status >= 300)
  expect(failed.map((entry) => `${entry.url} → ${entry.status}`), '消费型资源不是 2xx').toEqual([])
  const fallback = consumed.filter((entry) => entry.body !== null && looksLikeHtml(entry.body))
  // 判字节而不是判 MIME：vite 的静态服务不认识 .terrain，实测回的是**空** content-type
  // （自托管上 nginx 要在 mime.types 里补 application/vnd.quantized-mesh）。按 MIME 白名单判会把
  // 正常的地形腿判死——上一轮探针就栽在"只看 200"和"只看 MIME"这两个相反方向上。
  expect(fallback.map((entry) => entry.url), '有资产被 SPA 兜底页顶掉后仍被当数据用').toEqual([])
  const undersized = terrainTiles.filter((entry) => (entry.body?.length ?? 0) < 1_000)
  expect(undersized.map((entry) => `${entry.url} → ${entry.body?.length ?? 'no-body'}`), '地形瓦没有一张像样').toEqual([])

  // XYZ 探针未命中时，仍要从同源的高程阴影归档加载影像。
  if (probes.some((entry) => new URL(entry.url).pathname === '/basemaps/0/0/0.png' &&
    (entry.status === 404 || (entry.body !== null && looksLikeHtml(entry.body))))) {
    expect(consumed.some((entry) => new URL(entry.url).pathname === '/basemaps/relief.pmtiles')).toBe(true)
    expect(facts.imageryLayerCount, '探针被兜底页顶掉后，影像图层应当仍由本地归档提供').toBeGreaterThan(0)
  }
})

test('场景里的高程是真的：高原有起伏，另一处低瓦没有', async ({ page }) => {
  const facts = await settle(page, { waitForTerrain: true })

  expect(facts.handlePresent, '没挂上 ?mapDebug 句柄：装配面改了？').toBe(true)
  expect(facts.imageryLayerCount).toBeGreaterThan(0)
  // 椭球面地形在这里只会给 0/undefined，取到 4000 m 以上只可能是我们烘的 quantized-mesh 上了场景——
  // 所以这条就是"provider 是谁"的行为证据，不看被压缩过的类名（实测生产包里是 'hd'）。
  expect(facts.heightAtPlateau, `高原处取不到高程：${JSON.stringify(facts)}`).not.toBeNull()
  expect(facts.heightAtPlateau as number).toBeGreaterThan(4_000)
  // 只判"这里没有高原"：贴瓦边时引擎的裙边会把插值结果拖到几万米负值（已实测），
  // 所以下界不属地形资产的承诺，硬判就是假红。要判负值是否来自裙边，见 terrain-parse.spec.ts 的逐顶点反算。
  expect(facts.heightAtLowInterior, `低瓦内部本不该有起伏，实际 ${facts.heightAtLowInterior}`).toBeLessThan(1_000)

  // 私有字段只打印：升级挪了位置也只会少一项日志，不会把门禁搞成假红。
  console.log(`[视觉门禁] 渲染中的瓦 ${facts.renderedTileCount} 张，层级 ${facts.renderedLevels.join(',') || '无'}，相机高 ${facts.cameraHeightMeters?.toFixed(0)} m`)
})

test('画面上的默认署名是自托管说明，不是 Cesium ion 的 logo', async ({ page }) => {
  await settle(page)

  const credits = page.locator('.cesium-widget-credits').first()
  await expect(credits).toBeVisible()
  await expect(credits).toContainText('自托管')
  // P0 口径是"不依赖 Ion/令牌"：代码里没取 ion 资产不算数，画面上写着 ion 就是自相矛盾的证据。
  const html = await credits.innerHTML()
  expect(html).not.toMatch(/cesium\.com|ion-credit|Cesium ion/i)
})

test('整条链路没有把渲染相关异常吞进 console', async ({ page }) => {
  await settle(page)

  const renderRelated = [...pageErrors, ...consoleErrors].filter((text) => /render|terrain|imagery|quantized|Cesium|undefined is not|cannot read/i.test(text))
  expect(renderRelated, `渲染相关报错：${renderRelated.slice(0, 3).join(' | ')}`).toEqual([])
})

test('吉隆案例连续缩小时保留局部视野，切换全域后收起等高线图例', async ({ page }) => {
  const legend = page.getByText('500 m 等高距', { exact: true })
  const readHeight = async () => (await readSceneFacts(page)).cameraHeightMeters ?? Number.POSITIVE_INFINITY

  await page.getByRole('button', { name: '吉隆案例', exact: true }).click()
  await expect(legend).toBeVisible({ timeout: 25_000 })
  await expect.poll(readHeight).toBeLessThan(50_000)

  const zoomOut = page.getByRole('button', { name: '缩小地图', exact: true })
  for (let clicks = 0; clicks < 12; clicks += 1) await zoomOut.click()
  await expect.poll(readHeight).toBeGreaterThan(60_000)
  await expect.poll(readHeight).toBeLessThan(90_000)
  await expect(legend).toBeVisible()
  await expect(page.locator('.map-floatbar__hero')).not.toContainText('全球地形')

  const returnToCase = page.getByRole('button', { name: '返回吉隆地形' })
  for (let drags = 0; drags < 4 && !(await returnToCase.isVisible()); drags += 1) {
    await page.mouse.move(435, 530)
    await page.mouse.down()
    await page.mouse.move(1100, 530, { steps: 14 })
    await page.mouse.up()
  }
  await expect(returnToCase).toBeVisible()
  await expect(legend).toBeHidden()
  await returnToCase.click()
  await expect(legend).toBeVisible()

  await page.getByRole('button', { name: '西藏全域', exact: true }).click()
  await expect(legend).toBeHidden()
  await expect.poll(readHeight).toBeGreaterThan(600_000)
})

test('定位口岸后立即切到高德，加载失败仍保留口岸近景', async ({ page }) => {
  await page.route('https://webapi.amap.com/**', (route) => route.abort())
  await page.getByRole('button', { name: '吉隆案例', exact: true }).click()
  const legend = page.getByText('500 m 等高距', { exact: true })
  await expect(legend).toBeVisible({ timeout: 25_000 })
  await page.getByRole('button', { name: '定位口岸', exact: true }).click()
  await page.getByRole('button', { name: '看高德卫星', exact: true }).click({ timeout: 15_000 })
  await expect(page.locator('.map-floatnotes')).toContainText(/已切换到离线地形|正在使用本地地形/)
  await expect(page.locator('.map-floatbar__hero')).toContainText(/精细地形|口岸近景|口岸高清/, { timeout: 25_000 })
  await expect.poll(async () => (await readSceneFacts(page)).cameraHeightMeters ?? Infinity).toBeLessThan(16_000)
  await expect(page.getByRole('button', { name: '吉隆案例', exact: true })).toHaveAttribute('aria-pressed', 'true')
})

test('吉隆口岸放大后加载真实近景，保留道路与建筑轮廓', async ({ page }) => {
  const response = page.waitForResponse((item) => item.url().endsWith('/basemaps/gyirong-closeup.webp') && item.ok())
  await page.getByRole('button', { name: '吉隆案例', exact: true }).click()
  await page.getByRole('button', { name: '定位口岸', exact: true }).click()
  await response
  await expect(page.getByRole('link', { name: /Sentinel.*10 m/ })).toBeVisible()
  const zoom = page.getByRole('button', { name: '放大地图', exact: true })
  const detailedResponse = page.waitForResponse((item) => item.url().endsWith('/basemaps/gyirong-street.webp') && item.ok())
  for (let step = 0; step < 6; step += 1) await zoom.click()
  await detailedResponse
  await expect(page.getByRole('link', { name: /Vantor.*0\.8 m/ })).toBeVisible()
  await expect.poll(() => page.evaluate(() => {
    const debug = (window as unknown as { __aegisMap?: { viewer: import('cesium').Viewer } }).__aegisMap
    const details = debug?.viewer.dataSources.getByName('gyirong-closeup')[0]
    return details?.show && details.entities.values.some((item) => item.id.startsWith('building-'))
      && details.entities.values.some((item) => item.id.startsWith('local-road-'))
  })).toBe(true)
  await expect(page.locator('.map-reference__scale')).toContainText(/^(5|10|20|50) m$/)
})

test('吉隆剖面读取加密高程，移动采样点会更新地图测线', async ({ page }) => {
  await page.getByRole('button', { name: '吉隆案例', exact: true }).click()
  await page.getByRole('button', { name: '高程剖面', exact: true }).click()
  const reading = page.getByTestId('map-profile-reading')
  await expect(reading).toContainText('距上游 0.0 km', { timeout: 30_000 })
  const first = await reading.textContent()
  await page.getByRole('slider', { name: '高程剖面采样点' }).press('End')
  await expect(reading).toContainText('距上游 13.5 km')
  expect(await reading.textContent()).not.toBe(first)
  expect(requestUrls.some((url) => /\/terrain-real\/11\/.+\.terrain/.test(url))).toBe(true)
  expect(await page.evaluate(() => {
    const handle = (window as unknown as { __aegisMap: { viewer: import('cesium').Viewer } }).__aegisMap
    return handle.viewer.dataSources.getByName('terrain-profile')[0].entities.values.length
  })).toBe(2)
})

test('手机地图深链能直达地图，巡览与俯视控制都能点击', async ({ page }) => {
  await page.setViewportSize({ width: 390, height: 844 })
  await page.goto('/dashboard?mapDebug=1&basemap=offline#risk-map')
  const map = page.locator('#risk-map')
  await expect(map.locator(MAP_CANVAS)).toBeVisible({ timeout: 60_000 })
  await expect.poll(() => map.evaluate((el) => {
    const main = document.querySelector('.main-content')
    return el.getBoundingClientRect().top - (main?.getBoundingClientRect().top ?? 0)
  })).toBeLessThan(32)
  await map.getByRole('button', { name: '切换俯视视角' }).click()
  await expect(map.getByRole('button', { name: '切换倾斜视角' })).toBeVisible()
  await map.getByRole('button', { name: '飞行巡览', exact: true }).click()
  await map.getByRole('button', { name: '停止巡览', exact: true }).click()
  await expect(map.getByRole('button', { name: '飞行巡览', exact: true })).toBeVisible()
})

test('全屏和内嵌地图支持滚轮缩放，地图外仍可滚动总览', async ({ page }) => {
  const cameraHeight = async () => (await readSceneFacts(page)).cameraHeightMeters ?? 0
  const scrollPosition = () => page.locator('.main-content').evaluate((element) => element.scrollTop)

  for (const embedded of [false, true]) {
    if (embedded) {
      await page.goto('/dashboard?view=tibet&basemap=offline&mapDebug=1#risk-map')
      await expect(page.locator(MAP_CANVAS)).toBeVisible({ timeout: 60_000 })
    }
    const explorer = page.locator('button[aria-controls="map-explorer"][aria-expanded="true"]')
    if (await explorer.isVisible()) await explorer.click()
    await settle(page)
    const canvas = page.locator(MAP_CANVAS)
    const size = await canvas.boundingBox()
    expect(size).not.toBeNull()
    await canvas.hover({ position: { x: size!.width * 0.62, y: size!.height * 0.54 }, timeout: 10_000 })
    const before = await cameraHeight()
    const scrollBefore = await scrollPosition()
    expect(before).toBeGreaterThan(0)

    await page.mouse.wheel(0, -320)
    await expect.poll(cameraHeight).toBeLessThan(before * 0.99)
    await expect.poll(scrollPosition).toBe(scrollBefore)

    const closer = await cameraHeight()
    await page.mouse.wheel(0, 320)
    await expect.poll(cameraHeight).toBeGreaterThan(closer * 1.01)
    await expect.poll(scrollPosition).toBe(scrollBefore)
  }

  await page.locator('#risk-map-title').hover()
  const scrollBefore = await scrollPosition()
  await page.mouse.wheel(0, -300)
  await expect.poll(scrollPosition).toBeLessThan(scrollBefore)
})

test('总览地图可见时建场，离开视口暂停，返回后复用原场景', async ({ page }) => {
  await page.setViewportSize({ width: 1440, height: 900 })
  await page.goto('/dashboard?mapDebug=1&basemap=offline')
  await expect(page.getByRole('heading', { name: '现场监测' })).toBeVisible()
  await expect(page.locator(MAP_CANVAS)).toBeVisible({ timeout: 60_000 })
  const renders = () => page.evaluate(() => {
    const debug = (window as unknown as { __aegisMap?: { viewer: import('cesium').Viewer } }).__aegisMap
    return debug?.viewer.useDefaultRenderLoop
  })
  await expect.poll(renders).toBe(true)
  const initialCanvas = await page.locator(MAP_CANVAS).elementHandle()

  await page.getByRole('button', { name: '展开监测' }).click()
  await expect(page.locator('#overview-monitor-details').getByRole('heading', { name: '现场监测' })).toBeVisible()
  await page.setViewportSize({ width: 1440, height: 300 })
  await page.locator('.main-content').evaluate((element) => { element.scrollTop = element.scrollHeight })
  await expect.poll(renders).toBe(false)
  await page.setViewportSize({ width: 1440, height: 900 })
  await page.locator(MAP_CANVAS).scrollIntoViewIfNeeded()
  await expect.poll(renders).toBe(true)
  expect(await page.locator(MAP_CANVAS).evaluate((element, initial) => element === initial, initialCanvas)).toBe(true)
})

test('手机总览主动打开地图前不拉地图 SDK 或监测明细', async ({ page }) => {
  await page.setViewportSize({ width: 390, height: 844 })
  requestUrls = []
  await page.goto('/dashboard?basemap=offline')
  await expect(page.getByRole('button', { name: '打开交互地图' })).toBeVisible()
  await expect(page.locator('#risk-map .map-shell')).toHaveCount(0)
  await expect(page.locator('#overview-monitor-details')).toHaveCount(0)
  expect(requestUrls.some((url) => /webapi\.amap\.com|\/api\/v1\/telemetry(?:\?|$)/.test(url))).toBe(false)
  await page.getByRole('button', { name: '打开交互地图' }).click()
  await expect(page.locator(MAP_CANVAS)).toBeVisible({ timeout: 60_000 })
})

test('飞行途中降低渲染分辨率，停稳后恢复地形精度', async ({ page }) => {
  const quality = () => page.evaluate(() => {
    const debug = (window as unknown as { __aegisMap?: { viewer: import('cesium').Viewer } }).__aegisMap
    if (!debug) return { scale: 0, error: 0 }
    return { scale: debug.viewer.resolutionScale, error: debug.viewer.scene.globe.maximumScreenSpaceError }
  })
  await expect.poll(async () => (await quality()).error).toBe(2)
  const resting = await quality()
  // 低帧率软件渲染下，click 的等待可能跨过整段飞行。记录真正画出的帧，
  // 避免 Node 侧两次轮询都落在静止状态，也避免把丢失 viewer 当成缩小到 0。
  await page.evaluate((scale) => {
    const state = window as unknown as {
      __aegisMap: { viewer: import('cesium').Viewer }
      __aegisMovingFrame?: number
    }
    const viewer = state.__aegisMap.viewer
    const stop = viewer.scene.postRender.addEventListener(() => {
      if (viewer.resolutionScale > 0 && viewer.resolutionScale < scale && viewer.scene.globe.maximumScreenSpaceError > 2) {
        state.__aegisMovingFrame = viewer.resolutionScale
        stop()
      }
    })
  }, resting.scale)
  await page.getByRole('button', { name: '吉隆案例', exact: true }).click()
  await page.waitForFunction(() => Boolean((window as { __aegisMovingFrame?: number }).__aegisMovingFrame), undefined, { timeout: 12_000 })
  await expect.poll(quality, { timeout: 12_000 }).toEqual(resting)
})

/**
 * 等场景稳定：`requestRenderMode: true` 下 Cesium 只在"有变化"时重绘，
 * 不主动 requestRender 的话瓦会一直停在已请求未加载的状态（与静置轻薄本的现场行为一致）。
 */
async function settle(page: Page, options: { waitForTerrain?: boolean } = {}): Promise<SceneFacts> {
  const deadline = Date.now() + 60_000
  for (;;) {
    await page.evaluate(() => {
      const handle = (window as unknown as { __aegisMap?: { viewer?: { scene?: { requestRender?: () => void } } } }).__aegisMap
      handle?.viewer?.scene?.requestRender?.()
    })
    await page.waitForTimeout(150)
    const facts = await readSceneFacts(page)
    const terrainInScene = facts.heightAtPlateau !== null && facts.heightAtPlateau > 4_000
    if (terrainInScene) return facts
    if (!options.waitForTerrain && facts.renderedTileCount > 0 && facts.imageryLayerCount > 0) return facts
    if (Date.now() > deadline) return facts
  }
}

async function readSceneFacts(page: Page): Promise<SceneFacts> {
  // 页面里没有全局 Cesium，也没有 Node 侧的闭包变量可用：evaluate 体内只能用自己的字面量。
  return page.evaluate(([plateau, lowInterior]) => {
    const viewer = (window as unknown as { __aegisMap?: { viewer?: any } }).__aegisMap?.viewer
    if (!viewer) {
      return {
        handlePresent: false,
        tilesLoaded: false,
        renderedTileCount: 0,
        renderedLevels: [] as number[],
        imageryLayerCount: 0,
        cameraHeightMeters: null as number | null,
        heightAtPlateau: null as number | null,
        heightAtLowInterior: null as number | null,
      }
    }
    const globe = viewer.scene.globe
    const radians = (degrees: number) => (degrees * Math.PI) / 180
    // Globe.getHeight 只读 longitude/latitude 两个属性，不必请 Cesium 造 Cartographic。
    const heightAt = (point: { lon: number; lat: number }) => {
      const value = globe.getHeight({ longitude: radians(point.lon), latitude: radians(point.lat), height: 0 })
      return typeof value === 'number' && Number.isFinite(value) ? value : null
    }
    const rendered: any[] = globe._surface?._tilesToRender ?? []
    return {
      handlePresent: true,
      tilesLoaded: Boolean(globe.tilesLoaded),
      renderedTileCount: rendered.length,
      renderedLevels: [...new Set(rendered.map((tile) => tile.level as number))].sort((a, b) => a - b),
      imageryLayerCount: globe.imageryLayers ? globe.imageryLayers.length : 0,
      cameraHeightMeters: viewer.camera.positionCartographic ? viewer.camera.positionCartographic.height : null,
      heightAtPlateau: heightAt(plateau),
      heightAtLowInterior: heightAt(lowInterior),
    }
  }, [PLATEAU, LOW_INTERIOR])
}

/**
 * 主题翻面（阶段 1 后半 · Cesium 那一面）。
 *
 * WebGL 画布读不到 CSS 变量，所以这里把"画面内部到底跟没跟主题"变成可判定的东西：
 * 期望值**不从测试里写死**，而是当场从页面的 `--aeg-color-*` 变量里取——
 * DOM 与画布必须来自同一批令牌，任何一边自己抄了一份色值，这一条就红。
 *
 * 图元那一层看的是"翻转前后同一颗标记的颜色变没变"：`setTheme` 若只换了地球底色
 * 而没把图层重画（图元色是在 `entities.add()` 时烤进去的），这里读到的仍是上一档的颜色。
 * 缺少锚点资产时，图元换色由 viewer.theme.spec.ts 覆盖。
 */
test('画布内部随主题翻面：底色对得上页面令牌，图元在翻转后真的重画了', async ({ page }) => {
  await page.evaluate(() => localStorage.setItem('aegis.theme', 'dark'))
  await page.reload({ waitUntil: 'domcontentloaded' })
  await expect(page.locator(MAP_CANVAS)).toBeVisible({ timeout: 60_000 })
  await settle(page)

  const read = () =>
    page.evaluate(() => {
      const css = getComputedStyle(document.documentElement)
      const viewer = (window as unknown as { __aegisMap?: { viewer?: any } }).__aegisMap?.viewer
      /**
       * 归一成 `r,g,b` 再比：Cesium 的 `toCssColorString()` 对不透明色回的是 `rgb(14,23,40)`，
       * 而页面令牌写的是 `#0e1728`——两边同一支颜色、两种写法，直接字符串比会把合格的翻面判成红的
       * （第一趟就是这么红的，实际读数是 rgb(14,23,40) 对上 #0e1728）。
       */
      const rgbOf = (raw: string | null): string | null => {
        if (!raw) return null
        const text = raw.trim().toLowerCase()
        const rgb = text.match(/^rgba?\((\d+),\s*(\d+),\s*(\d+)/)
        if (rgb) return `${rgb[1]},${rgb[2]},${rgb[3]}`
        const hex = text.replace('#', '')
        const full = hex.length === 3 ? hex.split('').map((ch) => ch + ch).join('') : hex.slice(0, 6)
        if (/^[0-9a-f]{6}$/.test(full)) {
          return `${Number.parseInt(full.slice(0, 2), 16)},${Number.parseInt(full.slice(2, 4), 16)},${Number.parseInt(full.slice(4, 6), 16)}`
        }
        return text
      }
      const color = (holder: any, key: string): string | null => {
        const raw = holder?.[key]
        const value = raw && typeof raw.toCssColorString === 'function' ? raw : raw?.value
        return typeof value?.toCssColorString === 'function' ? rgbOf(value.toCssColorString()) : null
      }
      const points: Array<{ id: string; fill: string | null; outline: string | null }> = []
      for (const source of viewer?.dataSources?.values ?? []) {
        for (const entity of source?.entities?.values ?? []) {
          if (!entity?.point) continue
          points.push({ id: String(entity.id), fill: color(entity.point, 'color'), outline: color(entity.point, 'outlineColor') })
          if (points.length >= 8) break
        }
        if (points.length >= 8) break
      }
      return {
        theme: document.documentElement.dataset.theme ?? null,
        globe: color(viewer?.scene?.globe, 'baseColor'),
        backdrop: color(viewer?.scene, 'backgroundColor'),
        skyShown: viewer?.scene?.skyAtmosphere ? Boolean(viewer.scene.skyAtmosphere.show) : null,
        wantSunken: rgbOf(css.getPropertyValue('--aeg-color-sunken')),
        wantPage: rgbOf(css.getPropertyValue('--aeg-color-page')),
        points,
      }
    })

  const dark = await read()
  console.log(`[主题翻面] 深色档 ${JSON.stringify({ ...dark, points: dark.points.slice(0, 3) })}`)

  expect(dark.theme, 'localStorage 里写了 dark，画面却没落到深色档').toBe('dark')
  expect(dark.globe, `地球底色没跟着主题（画布=${String(dark.globe)}，本页令牌=${dark.wantSunken}）`).toBe(dark.wantSunken)
  expect(dark.backdrop, `画面外底色没跟着主题（画布=${String(dark.backdrop)}，本页令牌=${dark.wantPage}）`).toBe(dark.wantPage)
  expect(dark.skyShown, '天空大气还开着：深色档那条蓝色地平线辉光是画布里唯一不肯翻面的亮面').toBe(false)

  await page.locator('[data-testid="theme-light"]').click()
  await page.waitForTimeout(1_200)
  await settle(page)
  const light = await read()
  console.log(`[主题翻面] 浅色档 ${JSON.stringify({ ...light, points: light.points.slice(0, 3) })}`)

  expect(light.theme, '点了"浅"却没翻回浅色档').toBe('light')
  expect(light.globe, `浅色档的地球底色还是深色的那支（${String(light.globe)} vs ${light.wantSunken}）`).toBe(light.wantSunken)
  expect(light.backdrop, `浅色档的画面外底色还是深色的那支（${String(light.backdrop)} vs ${light.wantPage}）`).toBe(light.wantPage)
  expect(light.skyShown, '天空大气在浅色档也不该开着（两档同一口径）').toBe(false)

  /*
   * 图元重画这一面：本机 `public/basemaps/` 只有 README 与 pmtiles，区域锚点/灾害面两份烘焙资产不在，
   * 站点与预警全进「未定位清单」，场景里一颗图元都没有（实测 points=[]），所以这里能查就查、不能查就如实说，
   * **不为了凑图元去伪造一份锚点坐标**（那是"不硬编造事实"那条红线）。
   * 装配逻辑那半（翻档必须重画图元）由 `src/components/map/viewer.theme.spec.ts` 用假 Cesium 钉住。
   */
  console.log(`[主题翻面] 场景内图元 ${light.points.length} 颗（本机缺锚点资产时为 0，重画逻辑见 viewer.theme.spec.ts）`)
  const shared = light.points.filter((item) => dark.points.some((old) => old.id === item.id))
  if (shared.length > 0) {
    const repainted = shared.filter((item) => {
      const before = dark.points.find((old) => old.id === item.id)
      return before?.outline !== item.outline || before?.fill !== item.fill
    })
    expect(
      repainted.length,
      `翻转后 ${shared.length} 颗图元一颗都没换色：图元色是在 entities.add() 时烤进去的，说明 setTheme 没有重画图层`,
    ).toBeGreaterThan(0)
  }

  await page.screenshot({ path: join('test-results', 'e2e', 'map-canvas-light.png') })

  const zoomBy = (meters: number) => page.evaluate((distance) => {
    const { viewer } = (window as unknown as {
      __aegisMap: { viewer: { camera: { zoomIn(distance: number): void; zoomOut(distance: number): void }; scene: { requestRender(): void } } }
    }).__aegisMap
    if (distance > 0) viewer.camera.zoomOut(distance)
    else viewer.camera.zoomIn(-distance)
    viewer.scene.requestRender()
  }, meters)

  await zoomBy(6_000_000)
  await expect(page.locator('.map-floatbar__hero')).toContainText('全球地形')
  await expect.poll(() => requestUrls.some((url) => /NaturalEarthII\/.+\.jpg/.test(url))).toBe(true)
  await settle(page)
  const world = await read()
  expect(world.globe).toBe(world.wantSunken)
  expect(world.backdrop).toBe(world.wantPage)
  expect(world.skyShown).toBe(false)

  await zoomBy(-6_000_000)
  await expect(page.locator('.map-floatbar__hero')).toContainText('全域地形')
  const regional = await read()
  expect(regional.globe).toBe(regional.wantSunken)
  expect(regional.backdrop).toBe(regional.wantPage)
  expect(regional.skyShown).toBe(false)
})

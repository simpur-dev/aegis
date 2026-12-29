import { expect, test } from '@playwright/test'
import type { LatencyReport } from '../src/api/types'
import { checkEmptyMonitor, stubOverview } from './emptyOverview'

test('900px 指标列头在单行内，表格只在内部滚动', async ({ page }, info) => {
  await page.setViewportSize({ width: 900, height: 900 })
  // 长埋点名与带单位的数值会改变表格自动列宽，不能只在空表上量表头。
  const metrics = {
    sla_thresholds: {}, violations: {}, gateway_counters: {}, store: {},
    collaboration: { transactions: 0, success_rate: null, target: 0.9, pass: false },
    metrics: {
      ingest_end_to_end_seconds: { count: 28, unit: 's', p50: 0.001, p95: 0.002, p99: 0.002, max: 0.002, mean: 0.001, budget: 300 },
      workflow_instance_ms: { count: 6, unit: 'ms', p50: 99.229, p95: 192.304, p99: 192.372, max: 192.372, mean: 107.4 },
    },
  } satisfies LatencyReport
  await page.route('**/api/v1/metrics/latency', route => route.fulfill({ json: metrics }))
  await page.goto('/metrics')
  const sample = page.locator('.metrics-table th').filter({ hasText: /^样本$/ })
  await expect(sample).toBeVisible()
  await expect(page.getByTestId('metrics-reload')).toHaveAttribute('aria-busy', 'false')
  await page.evaluate(() => document.fonts.ready)
  const duration = page.locator('.metrics-table td').filter({ hasText: '192.304 ms' })
  await expect(duration).toBeVisible()
  const layout = await sample.evaluate(el => {
    const range = document.createRange()
    range.selectNodeContents(el)
    return {
      lines: new Set([...range.getClientRects()].filter(r => r.width > 0).map(r => Math.round(r.top))).size,
      clipped: el.clientWidth < el.scrollWidth,
      overflow: document.documentElement.scrollWidth > innerWidth,
    }
  })
  expect(layout).toEqual({ lines: 1, clipped: false, overflow: false })
  await expect(duration).toHaveCSS('white-space', 'nowrap')
  await expect(page.locator('.metrics-table')).toContainText('流程实例耗时')
  await page.screenshot({ path: info.outputPath('metrics-900.png'), fullPage: true })
})

test('指标加载中开启减动效，停止旋转并保留文字提示', async ({ page }, info) => {
  await page.emulateMedia({ reducedMotion: 'no-preference' })
  let release!: () => void
  const pending = new Promise<void>(resolve => { release = resolve })
  await page.route('**/api/v1/metrics/latency', async route => {
    await pending
    await route.continue()
  })
  const button = page.getByTestId('metrics-reload')
  const spinning = () => button.evaluate(el => el.getAnimations({ subtree: true })
    .filter(anim => anim.playState === 'running' && anim.effect?.getTiming().iterations === Infinity).length)
  try {
    await page.goto('/metrics')
    await expect(button).toHaveAttribute('aria-busy', 'true')
    await expect.poll(spinning).toBeGreaterThan(0)
    await page.emulateMedia({ reducedMotion: 'reduce' })
    await expect.poll(spinning).toBe(0)
    await expect(button).toBeDisabled()
    await expect(button).toHaveAttribute('aria-busy', 'true')
    await expect(button.getByText('正在读取指标')).toBeVisible()
    await page.screenshot({ path: info.outputPath('reduced-motion-loading.png') })
  } finally {
    release()
  }
  await expect(button).toHaveAttribute('aria-busy', 'false')
  await expect(button).toBeEnabled()
  await expect(button).toContainText('重新获取')
})

test('无数据时监测摘要和展开明细不重复显示', async ({ page }, info) => {
  await page.setViewportSize({ width: 1440, height: 900 })
  await stubOverview(page)
  await page.goto('/dashboard')
  await checkEmptyMonitor(page)
  await page.screenshot({ path: info.outputPath('empty-dashboard.png') })
})

test('缺失在线数不显示伪零或 undefined，刷新可恢复', async ({ page }) => {
  await stubOverview(page)
  await page.route('**/api/v1/agents', route => route.fulfill({ json: { items: [] } }), { times: 1 })
  await page.goto('/dashboard')
  const summary = page.getByTestId('agent-panel-summary')
  await expect(summary).toHaveText('暂不可用')
  await expect(page.getByTestId('agent-panel')).not.toContainText('暂无注册智能体')
  await page.getByTestId('dashboard-refresh').click()
  await expect(summary).toHaveText('在线 0 / 0')
})

for (const dpr of [1, 2, 3]) {
  test.describe(`字标 ${dpr}x`, () => {
    test.use({ deviceScaleFactor: dpr })
    test('深浅主题只加载对应像素密度的小图', async ({ page }, info) => {
      await page.setViewportSize(dpr === 3 ? { width: 390, height: 844 } : { width: 1440, height: 900 })
      const requests: string[] = []
      page.on('request', req => {
        if (/\/aegis-wordmark.*\.png/.test(req.url())) requests.push(new URL(req.url()).pathname)
      })
      for (const theme of ['dark', 'light']) {
        if (theme === 'dark') {
          await page.addInitScript(() => {
            if (!localStorage.getItem('aegis.theme')) localStorage.setItem('aegis.theme', 'dark')
          })
          await page.goto('/metrics')
        } else {
          await page.evaluate(() => localStorage.setItem('aegis.theme', 'light'))
          await page.reload()
        }
        await expect(page.locator('html')).toHaveAttribute('data-theme', theme)
        const mark = page.getByTestId('brand')
        await expect(mark).toBeVisible()
        const src = await mark.locator('img').evaluate(async img => {
          if (!(img instanceof HTMLImageElement)) throw new Error('未找到字标图片')
          await img.decode()
          return new URL(img.currentSrc).pathname
        })
        expect(src).toBe(`/aegis-wordmark-${dpr}x.png`)
        await mark.screenshot({ path: info.outputPath(`brand-${dpr}x-${theme}.png`) })
      }
      expect([...new Set(requests)]).toEqual([`/aegis-wordmark-${dpr}x.png`])
    })
  })
}

for (const width of [1440, 900]) {
  test(`编排画布填满底纹上方工作区，底部节点可编辑 @${width}`, async ({ page }, info) => {
    await page.setViewportSize({ width, height: 900 })
    await page.goto('/workflow')
    const canvas = page.getByTestId('workflow-canvas')
    await expect(canvas).toBeVisible()
    await page.getByTestId('toolbar-add').click()
    await page.getByPlaceholder('搜索节点').fill('开始')
    await page.locator('.block-selector__row').filter({ hasText: '开始' }).first().click()
    const node = page.locator('.wf-node').first()
    await expect(node).toBeVisible()
    const close = page.getByTestId('panel-close')
    await close.click()
    await expect(close).toBeHidden()
    const layout = await canvas.evaluate(el => {
      const host = el.closest('.main-content.is-immersive')!
      return {
        bottom: el.getBoundingClientRect().bottom, hostBottom: host.getBoundingClientRect().bottom,
        reserved: parseFloat(getComputedStyle(host).marginBlockEnd), height: innerHeight,
      }
    })
    expect(layout.bottom).toBeCloseTo(layout.hostBottom, 0)
    expect(layout.bottom + layout.reserved).toBeCloseTo(layout.height, 0)
    expect(layout.reserved).toBeLessThanOrEqual(90)
    await node.hover()
    const box = (await node.boundingBox())!
    const targetY = layout.bottom - box.height / 2 - 24
    await page.mouse.down()
    await page.mouse.move(width / 2, targetY, { steps: 24 })
    await page.mouse.up()
    await expect.poll(async () => {
      const position = (await node.boundingBox())!
      return Math.abs(position.y + position.height - (layout.bottom - 24))
    }).toBeLessThan(16)
    await page.screenshot({ path: info.outputPath(`workflow-bottom-${width}.png`) })
    await node.click()
    await expect(close).toBeVisible()
  })
}

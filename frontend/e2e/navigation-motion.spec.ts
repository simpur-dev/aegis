import { expect, test, type Locator } from '@playwright/test'

async function aligned(group: Locator, selector = '[aria-current]') {
  await expect.poll(() => group.evaluate((track, selector) => {
    const indicator = track.querySelector('.tab-glider')!.getBoundingClientRect()
    const target = track.querySelector(selector)?.getBoundingClientRect()
    if (!target || !indicator.width) return Infinity
    return Math.max(Math.abs(indicator.left - target.left), Math.abs(indicator.width - target.width),
      Math.abs(indicator.top - target.top))
  }, selector)).toBeLessThan(1)
}

test('慢速直达实时摄取页时，首帧选区正确且不误报离线', async ({ page }) => {
  let release!: () => void
  const gate = new Promise<void>(resolve => { release = resolve })
  await page.route('**/*DataProcessingView*', async route => {
    await gate
    await route.continue()
  })
  await page.route('**/healthz', async route => {
    await gate
    await route.fulfill({ json: { status: 'ok', version: 'test' } })
  })
  try {
    await page.goto('/data-processing?view=live', { waitUntil: 'commit' })
    await expect(page.locator('.route-opening')).toBeVisible()
    await expect(page.locator('.topnav [aria-current]')).toContainText('数据处理')
    await expect(page.locator('.workspace-nav [aria-current]')).toHaveText('实时摄取批次')
    await expect(page.getByTestId('nav-status')).toContainText('后端连接中')
    await expect(page.getByTestId('nav-status').locator('.bad')).toHaveCount(0)
    await aligned(page.locator('.topnav'))
  } finally {
    release()
  }
  await expect(page.locator('.batch-filter')).toBeVisible()
  await expect(page.getByTestId('nav-status')).toContainText('后端在线')
  await aligned(page.locator('.workspace-nav'))
})

test('懒加载完成前就滑动，反向连点从当前画面接续', async ({ page }) => {
  await page.setViewportSize({ width: 1440, height: 900 })
  await page.goto('/monitor#drill')
  const nav = page.locator('.topnav')
  await aligned(nav)
  // 在同一个任务内读帧，不依赖网络快慢或 CI 的截图帧率。
  const sample = await nav.evaluate((track) => {
    const marker = track.querySelector<HTMLElement>('.tab-glider')!
    const links = track.querySelectorAll('a')
    const start = marker.getBoundingClientRect()
    const end = links[3].getBoundingClientRect()
    links[3].click()
    const semantic = track.querySelector('[aria-current]') === links[0]
    const motion = marker.getAnimations()[0]
    motion.currentTime = Number(motion.effect!.getTiming().duration) * .52
    const middle = marker.getBoundingClientRect()
    links[1].click()
    const reversed = marker.getBoundingClientRect()
    return {
      semantic,
      progress: (middle.x - start.x) / (end.x - start.x),
      jump: Math.max(Math.abs(reversed.x - middle.x), Math.abs(reversed.width - middle.width)),
      flights: marker.getAnimations().length,
    }
  })
  expect(sample.semantic).toBe(true)
  expect(sample.progress).toBeGreaterThan(.5)
  expect(sample.progress).toBeLessThan(.95)
  expect(sample.jump).toBeLessThan(1)
  expect(sample.flights).toBe(1)
  await expect(page).toHaveURL(/\/workflow$/)
  await expect(page.getByTestId('nav-research')).toHaveAttribute('aria-current', 'page')
  await aligned(nav)
})

test('二级导航、短筛选和主题切换支持键盘、返回和减少动态效果', async ({ page }) => {
  await page.goto('/data-processing')
  const sub = page.locator('.workspace-nav')
  await aligned(sub)
  await sub.getByRole('link', { name: '实时摄取批次' }).press('Enter')
  await expect(page).toHaveURL(/view=live/)
  await aligned(sub)
  const group = page.locator('.batch-filter')
  const issues = group.getByRole('button', { name: '有异常' })
  const inFlight = await group.evaluate(async el => {
    el.querySelectorAll('button')[1].click()
    await new Promise<void>(resolve => requestAnimationFrame(() => resolve()))
    const marker = el.getAnimations({ subtree: true }).find(a => (a.effect as KeyframeEffect)?.pseudoElement === '::after')
    el.querySelectorAll('button')[0].click()
    return Boolean(marker)
  })
  expect(inFlight).toBe(true)
  await issues.press('Space')
  await expect(issues).toHaveAttribute('aria-pressed', 'true')
  await expect(issues).toBeFocused()
  await expect.poll(() => group.evaluate((el) => {
    const item = el.querySelector('[aria-pressed="true"]')!.getBoundingClientRect()
    const style = getComputedStyle(el, '::after')
    const x = new DOMMatrixReadOnly(style.transform).e + parseFloat(style.width) / 2
    return Math.abs(item.x - el.getBoundingClientRect().x + item.width / 2 - el.clientLeft - x)
  })).toBeLessThan(1)
  await page.emulateMedia({ reducedMotion: 'reduce' })
  await page.goBack()
  await expect(sub.getByRole('link', { name: '离线处理' })).toHaveAttribute('aria-current', 'page')
  await aligned(sub)
  await page.locator('.theme-switch [aria-pressed="false"]').click()
  await aligned(page.locator('.theme-switch'), '[aria-pressed="true"]')
  expect(await page.locator('.tab-glider').evaluateAll(nodes => nodes.flatMap(n => n.getAnimations()).length)).toBe(0)
})

test('手机底栏高亮跟随图标，切换断点后重定位', async ({ page }) => {
  await page.setViewportSize({ width: 390, height: 844 })
  await page.goto('/monitor#drill')
  await expect(page).toHaveURL(/\/monitor#drill$/)
  await expect(page.getByTestId('drill-workspace')).toBeVisible()
  const mobile = page.getByTestId('mobile-nav')
  const icon = '[aria-current] .mobile-nav__icon'
  await aligned(mobile, icon)
  await page.getByTestId('mobile-nav-data').click()
  await expect(page.getByTestId('mobile-nav-data')).toHaveAttribute('aria-current', 'page')
  await aligned(mobile, icon)
  await page.setViewportSize({ width: 1220, height: 800 })
  await aligned(page.locator('.topnav'))
  await page.setViewportSize({ width: 320, height: 640 })
  await aligned(mobile, icon)
  await page.getByTestId('mobile-assistant').click()
  await expect(page).toHaveURL(/\/assistant/)
  await expect(mobile.locator('.tab-glider')).toBeHidden()
})

test('流程编排取消离开时，高亮退回原入口，保留未保存的内容', async ({ page }) => {
  // 仅在当前页面制造未保存状态，禁止自动保存写入服务端。
  await page.route('**/api/**', route => route.request().method() === 'GET' ? route.continue() : route.abort())
  await page.goto('/workflow')
  const nav = page.locator('.topnav')
  const name = page.getByRole('textbox', { name: '流程名称' })
  await name.fill('导航取消测试')
  await name.blur()
  await page.getByTestId('nav-data').click()
  await expect(page.getByTestId('nav-data')).toHaveAttribute('data-glide-active', '')
  await expect(page.getByTestId('nav-research')).toHaveAttribute('aria-current', 'page')
  await page.getByRole('button', { name: '取消，先回去保存' }).click()
  await expect(page.getByTestId('nav-research')).toHaveAttribute('data-glide-active', '')
  await aligned(nav)
  await expect(page).toHaveURL(/\/workflow$/)
  await expect(name).toHaveValue('导航取消测试')
  await expect(page).toHaveTitle(/流程编排|多智能体研究/)
})

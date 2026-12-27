import { test, expect, type Locator, type Page } from '@playwright/test'

const live = process.env.AEGIS_ASSISTANT_LIVE === '1'
const position = (el: Locator) => el.evaluate(node => node.scrollTop)
const available = (el: Locator) => el.evaluate(node => node.scrollHeight - node.clientHeight)
const top = (el: Locator) => el.evaluate(node => node.getBoundingClientRect().top)

async function wheelBothWays(page: Page, panel: Locator, name: string) {
  await expect(panel).toBeVisible()
  await expect.poll(() => available(panel)).toBeGreaterThan(40)
  await panel.hover()
  const start = await position(panel)
  await page.mouse.wheel(0, 100)
  await expect.poll(() => position(panel)).toBeGreaterThan(start)
  const down = await position(panel)
  await page.mouse.wheel(0, -100)
  await expect.poll(() => position(panel)).toBe(start)
  console.log(name, 'scrollTop', start, down, await position(panel))
}

async function drag(page: Page, handle: Locator, dy: number, dx = 0) {
  const box = (await handle.boundingBox())!
  const x = box.x + box.width / 2
  const y = box.y + box.height / 2
  await page.mouse.move(x, y)
  await page.mouse.down()
  await page.mouse.move(x + dx, y + dy, { steps: 5 })
  await page.mouse.up()
}

test.use({ viewport: { width: 1440, height: 900 } })

test('告警和处置共用一条分隔线，拖动、按键和复位都跟随操作方向', async ({ page }) => {
  await page.goto('/assistant')
  const side = page.getByTestId('assistant-side')
  const split = side.getByRole('separator')
  const other = page.getByTestId('handling-pane')
  await expect(split).toBeVisible()
  await expect(side.locator('.side-pane__handle')).toHaveCount(1)
  const original = await top(split)
  for (const delta of [60, -90]) {
    const before = await top(split)
    const lower = await top(other)
    await drag(page, split, delta)
    await expect.poll(async () => Math.round((await top(split)) - before)).toBe(delta)
    expect(Math.round((await top(other)) - lower)).toBe(delta)
    expect(await top(other)).toBeCloseTo((await top(split)) + (await split.boundingBox())!.height)
  }
  const after = await top(split)
  await split.press('ArrowDown')
  await expect.poll(() => top(split)).toBeCloseTo(after + 24)
  await split.press('ArrowUp')
  await expect.poll(() => top(split)).toBeCloseTo(after)
  await page.reload()
  await expect.poll(() => top(split)).toBeCloseTo(after)
  await split.dblclick()
  await expect.poll(() => top(split)).toBeCloseTo(original)
  await page.getByTestId('expand-alerts').click()
  await expect(split).toBeHidden()
  await page.getByTestId('expand-alerts').click()
  await expect.poll(() => top(split)).toBeCloseTo(original)
})

test('整台高度、助手悬浮入口和抽屉宽度跟随拖动方向', async ({ page }) => {
  await page.goto('/assistant')
  const desk = page.getByTestId('assistant-desk')
  const handle = page.getByTestId('desk-handle')
  await handle.scrollIntoViewIfNeeded()
  const height = async () => Math.round((await desk.boundingBox())!.height)
  const start = await height()
  await drag(page, handle, -72)
  await expect.poll(height).toBe(start - 72)
  await drag(page, handle, 48)
  await expect.poll(height).toBe(start - 24)

  await page.goto('/warnings')
  const dock = page.getByTestId('assistant-dock')
  await dock.hover()
  const dockStart = await top(dock)
  await drag(page, dock, -68)
  await expect.poll(() => top(dock)).toBeCloseTo(dockStart - 68)
  await dock.click()
  const resize = page.getByRole('separator', { name: '调整助手侧栏宽度' })
  await resize.hover()
  const x = async () => Math.round((await resize.boundingBox())!.x)
  const left = await x()
  await drag(page, resize, 0, -64)
  await expect.poll(x).toBeLessThanOrEqual(left - 60)
  await drag(page, resize, 0, 32)
  await expect.poll(x).toBeGreaterThanOrEqual(left - 36)
  expect(await x()).toBeLessThanOrEqual(left - 28)
})

test.describe('在案台账与相邻页面的原生滚轮方向', () => {
  test.skip(!live, '本机只读验证，需要足够多的告警、处置任务和在线智能体')
  test('桌面两侧的滚动互不干扰', async ({ page }) => {
    await page.goto('/assistant')
    const alerts = page.locator('.side-pane--alerts .side-pane__body')
    const handling = page.locator('.side-pane--handling .side-pane__body')
    await expect(page.getByTestId('alert-card').first()).toBeVisible()
    await expect(page.getByTestId('space-task').first()).toBeVisible()
    await page.getByTestId('alerts-pane-handle').hover()
    await page.screenshot({ path: '../.tmp-verify/assistant-audit/splitter.png', animations: 'disabled' })
    await wheelBothWays(page, alerts, '在案告警')
    await page.mouse.wheel(0, 170)
    await expect.poll(() => position(alerts)).toBe(170)
    expect(await position(handling)).toBe(0)
    const refresh = page.waitForResponse(response => response.url().includes('/api/v1/alerts?') && response.ok())
    // Playwright 的 locator.click() 会先自动滚动到按钮原始位置。直接点当前可见的吸顶按钮。
    const box = (await page.getByTestId('alert-refresh').boundingBox())!
    await page.mouse.click(box.x + box.width / 2, box.y + box.height / 2)
    await refresh
    await expect(page.getByTestId('alert-refresh')).toBeEnabled()
    expect(await position(alerts)).toBe(170)
    await wheelBothWays(page, handling, '处置空间')
    expect(await position(alerts)).toBe(170)
    await page.getByTestId('caps-disclosure').click()
    await wheelBothWays(page, page.getByTestId('timeline'), '全部指令')
    await page.getByTestId('expand-alerts').click()
    await wheelBothWays(page, alerts, '展开在案告警')
    expect(await position(page.locator('.main-content'))).toBe(0)
  })

  test('抽屉、告警与任务、数据目录和在线智能体列表', async ({ page }) => {
    await page.goto('/warnings#handling')
    await expect(page.getByTestId('alert-card').first()).toBeVisible()
    await wheelBothWays(page, page.locator('.main-content'), '告警与任务')
    await page.getByTestId('assistant-dock').click()
    await page.getByTestId('dock-toggle-alerts').click()
    await wheelBothWays(page, page.getByTestId('dock-pane'), '助手抽屉')
    await page.goto('/data-processing')
    await wheelBothWays(page, page.locator('.catalog-pane'), '数据目录')
    await page.goto('/dashboard')
    await page.getByRole('button', { name: '展开智能体列表' }).click()
    await wheelBothWays(page, page.locator('#overview-agents-list'), '在线智能体')
  })

  test('手机布局的在案告警', async ({ page }) => {
    await page.setViewportSize({ width: 390, height: 844 })
    await page.goto('/assistant')
    await page.getByTestId('dock-toggle-alerts').click()
    await wheelBothWays(page, page.getByTestId('dock-pane'), '手机告警')
  })
})

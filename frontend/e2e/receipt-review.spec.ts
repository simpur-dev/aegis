import { expect, test } from '@playwright/test'

const warning = 'wrn_0123456789abcdefabcd'
const published = {
  review_id: 'rev_0123456789abcdef', event_id: 'evt_history', region: '波密', hazard_type: 'debris_flow',
  status: 'published', kind: 'advice', created_at: '2026-01-02T00:00:00Z', published_at: '2026-01-02T01:00:00Z',
  ai_analysis: {}, ai_advice: {}, advice: [{ text: '复核雨量记录' }], knowledge_refs: [],
  history: [{ action: 'publish', actor: 'reviewer', at: '2026-01-02T01:00:00Z' }],
}

test.beforeEach(async ({ page }) => {
  // 后注册的路由给出具体场景，其余接口不访问开发机上的默认服务。
  await page.route('**/api/**', route => route.fulfill({ status: 503, json: {} }))
  await page.route('**/api/v1/datasets', route => route.fulfill({ json: { storage: 'memory', items: [] } }))
})

test('预警追溯在失败、未命中和响应不匹配时都不展示其他回执', async ({ page }) => {
  const reads: string[] = []
  let state = 0
  await page.route('**/datasets/*/consumption*', route => {
    reads.push(route.request().url())
    return route.fulfill({ json: { items: [] } })
  })
  await page.route('**/datasets/lineage*', route => {
    const items = state === 2 ? [{ dataset_id: 'telemetry', trace_id: 'unrelated', evidence: { warning_id: 'wrong' } }] : []
    return route.fulfill({ status: state === 0 ? 503 : 200, json: { items } })
  })
  await page.goto('/data-processing?panel=storage&dataset=telemetry&warning=' + warning)
  await expect(page).toHaveURL(/\/data-processing\?.*warning=/)
  await expect(page.locator('.workbench [role=alert] button', { hasText: '重试' })).toBeVisible()
  state = 1
  await page.locator('.workbench [role=alert] button', { hasText: '重试' }).click()
  await expect(page.getByText('这条链路暂无已保存的数据使用回执。')).toBeVisible()
  state = 2
  await page.reload()
  await expect(page.getByText('这条链路暂无已保存的数据使用回执。')).toBeVisible()
  await expect(page.locator('.usage-row')).toHaveCount(0)
  expect(reads).toEqual([])
})

for (const width of [320, 390]) {
  test(`告警与任务在 ${width}px 可搜索且页头助手可用`, async ({ page }) => {
    await page.setViewportSize({ width, height: width === 320 ? 640 : 844 })
    await page.goto('/warnings')
    await expect(page).toHaveURL(/\/warnings$/)
    await expect(page.getByRole('region', { name: '告警与任务' })).toBeVisible()
    await expect(page.getByTestId('mobile-assistant')).toBeVisible()
    const input = page.getByTestId('warning-search')
    await input.scrollIntoViewIfNeeded()
    await expect(page.getByTestId('assistant-dock')).toBeHidden()
    await input.click()
    await expect(input).toBeFocused()
    await input.fill('波密')
    await expect(input).toHaveValue('波密')
    expect(await page.evaluate(() => document.documentElement.scrollWidth)).toBeLessThanOrEqual(width)
  })
}

test('审核队列首次失败、保留旧数据、恢复联网及已发布只读', async ({ page }) => {
  let failed = true
  let items = [published]
  await page.route('**/hazards/reviews*', route => route.fulfill({
    status: failed ? 503 : 200, json: failed ? {} : { count: items.length, items },
  }))
  await page.route('**/hazards/reviews/rev_0123456789abcdef', route => route.fulfill({ json: published }))
  await page.goto('/reviews')
  await expect(page.getByTestId('review-queue-error')).toBeVisible()
  await expect(page.getByTestId('review-list')).toHaveCount(0)
  await expect(page.getByText('当前没有待审核的建议草稿。')).toHaveCount(0)
  await expect(page.locator('.review__toolbar h2')).toHaveText('审核队列')
  failed = false
  await page.getByTestId('review-refresh').click()
  await expect(page.getByTestId('review-list')).toContainText('波密')
  failed = true
  await page.getByTestId('review-refresh').click()
  await expect(page.getByTestId('review-queue-error')).toContainText('保留')
  await expect(page.getByTestId('review-list')).toContainText('波密')
  await page.getByTestId('review-item-rev_0123456789abcdef').click()
  await expect(page.getByTestId('review-published')).toBeVisible()
  await expect(page.getByTestId('review-action-reject')).toHaveCount(0)
  await expect(page.getByTestId('review-action-revise')).toBeVisible()
  await expect(page.locator('[data-testid="review-advice"] textarea')).toHaveJSProperty('readOnly', true)
  failed = false
  items = []
  await page.evaluate(() => window.dispatchEvent(new Event('online')))
  await expect(page.getByTestId('review-queue-error')).toHaveCount(0)
  await expect(page.getByText('当前没有待审核的建议草稿。')).toBeVisible()
})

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

test('手机总览在打开地图与助手前不预载重型组件', async ({ page }) => {
  await page.setViewportSize({ width: 390, height: 844 })
  const heavy: string[] = []
  page.on('request', req => {
    const url = new URL(req.url())
    if (url.hostname.endsWith('.amap.com') || /\/(Cesium|AmapMap|MapView|AssistantPanel)-.*\.js$/i.test(url.pathname)) {
      heavy.push(url.pathname)
    }
  })
  await page.goto('/dashboard')
  await expect(page).toHaveURL(/\/dashboard$/)
  await expect(page.getByRole('button', { name: '打开交互地图' })).toBeVisible()
  await expect(page.getByTestId('dashboard-refresh')).toBeEnabled()
  const bytes = await page.evaluate(() => (performance.getEntriesByType('resource') as PerformanceResourceTiming[])
    .filter(row => new URL(row.name).pathname.endsWith('.js'))
    .reduce((sum, row) => sum + row.decodedBodySize, 0))
  expect(heavy).toEqual([])
  expect(bytes).toBeGreaterThan(0)
  // 旧的全量组件包单独就有 1,483,550 字节。防止它重新进入移动首屏。
  expect(bytes).toBeLessThan(1_483_550)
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
  test(`告警与任务在 ${width}px 可搜索且底栏助手可用`, async ({ page }) => {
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
  await page.route('**/hazards/reviews*', route => {
    const status = new URL(route.request().url()).searchParams.get('status')
    const matches = items.filter(item => item.status === status)
    return route.fulfill({ status: failed ? 503 : 200, json: failed ? {} : { count: matches.length, total: matches.length, items: matches } })
  })
  await page.route('**/hazards/reviews/rev_0123456789abcdef', route => route.fulfill({ json: published }))
  await page.goto('/reviews')
  await expect(page.getByTestId('review-queue-error')).toBeVisible()
  await expect(page.getByTestId('review-list')).toHaveCount(0)
  await expect(page.getByText('当前没有待审核的建议草稿。')).toHaveCount(0)
  await expect(page.locator('.review__toolbar h2')).toHaveText('审核队列')
  failed = false
  await page.getByTestId('review-refresh').click()
  await expect(page.getByText('当前没有待审核的建议草稿。')).toBeVisible()
  await page.getByRole('button', { name: '已发布' }).click()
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
  await expect(page.getByText('该状态下暂无审核记录。')).toBeVisible()
})

test('审核按状态和游标取数，窄屏翻页保留总数，旧响应不覆盖当前队列', async ({ page }) => {
  await page.setViewportSize({ width: 320, height: 640 })
  const rows = Array.from({ length: 21 }, (_, index) => ({
    ...published, status: 'ai_draft', published_at: null, region: '待审区域' + (index + 1),
    review_id: 'rev_' + index.toString(16).padStart(16, '0'),
  }))
  let finish!: () => void
  const delay = new Promise<void>(resolve => { finish = resolve })
  await page.route('**/hazards/reviews*', async route => {
    const params = new URL(route.request().url()).searchParams
    const state = params.get('status')
    const cursor = params.get('after')
    if (state === 'published') await delay
    const items = state === 'published' ? [published] : state !== 'ai_draft' ? [] : cursor === 'more' ? rows.slice(20) : rows.slice(0, 20)
    await route.fulfill({ json: {
      count: items.length, total: state === 'ai_draft' ? 21 : items.length,
      next_after: items.length === 20 ? 'more' : null, items,
    } })
  })
  await page.goto('/reviews')
  await expect(page).toHaveURL(/\/reviews$/)
  await expect(page.getByTestId('mobile-assistant')).toBeVisible()
  await expect(page.getByTestId('assistant-dock')).toBeHidden()
  const list = page.getByTestId('review-list')
  await expect(list.locator('li')).toHaveCount(20)
  await expect(list.locator('time').first()).toHaveText('2026-01-02 08:00')
  await expect(page.locator('.review__toolbar h2')).toContainText('21')
  const requested = page.waitForRequest(r => r.url().includes('/hazards/reviews?') && r.url().includes('after=more'))
  await page.getByRole('button', { name: '下一页' }).click()
  expect(new URL((await requested).url()).searchParams.get('limit')).toBe('20')
  await expect(list.locator('li')).toHaveCount(1)
  await expect(list).toContainText('待审区域21')
  await page.getByRole('button', { name: '上一页' }).click()
  await expect(list.locator('li')).toHaveCount(20)
  await page.getByRole('button', { name: '已发布' }).click()
  await page.getByRole('button', { name: '已驳回' }).click()
  await expect(page.getByText('该状态下暂无审核记录。')).toBeVisible()
  finish()
  await expect(list.locator('li')).toHaveCount(0)
  expect(await page.evaluate(() => document.documentElement.scrollWidth)).toBeLessThanOrEqual(320)
})

test('审核意见仅在同一修订恢复，取消切换保留输入，个人身份不进入草稿', async ({ page }) => {
  const item = { ...published, status: 'ai_draft', published_at: null }
  const other = { ...item, review_id: 'rev_0123456789abcdee', region: '吉隆' }
  await page.route('**/hazards/reviews*', route => route.fulfill({ json: { count: 2, total: 2, items: [item, other] } }))
  await page.route('**/hazards/reviews/rev_*', route => route.fulfill({ json: route.request().url().endsWith(item.review_id) ? item : other }))
  await page.goto('/reviews?review=' + item.review_id)
  const note = page.getByTestId('review-note')
  await page.getByTestId('review-reviewer').fill('个人身份测试')
  await note.fill('请核对采集时间')
  page.once('dialog', dialog => dialog.dismiss())
  await page.getByTestId('review-item-' + other.review_id).click()
  await expect(note).toHaveValue('请核对采集时间')
  const stored = await page.evaluate(id => JSON.parse(sessionStorage.getItem('aegis.review.draft.' + id)!), item.review_id)
  expect(Object.keys(stored).sort()).toEqual(['advice', 'note', 'revision'])
  page.once('dialog', dialog => dialog.accept())
  await page.getByTestId('review-item-' + other.review_id).click()
  await expect(note).toHaveValue('')
  await page.goBack()
  await expect(note).toHaveValue('请核对采集时间')
  item.history.push({ ...item.history[0], action: 'review' })
  await page.reload()
  await expect(note).toHaveValue('')
})

test('全域图层区分有效点、已核验空分区与未配置', async ({ page }) => {
  let configured = true
  await page.route('**/basemaps/region-anchors.json', route => route.fulfill({
    json: configured ? { items: [{ code: '540121', name_zh: '测试区划', lon: 91, lat: 30 }] }
      : { status: 'unconfigured', items: [] },
  }))
  await page.route('**/basemaps/hazard-zones.geojson', route => route.fulfill({
    json: { type: 'FeatureCollection', features: [], ...(configured ? {} : { status: 'unconfigured' }) },
  }))
  for (const active of [true, false]) {
    configured = active
    if (active) await page.goto('/map?view=tibet&basemap=offline')
    else await page.reload()
    await page.getByTestId('map-settings').click()
    const status = page.getByTestId('map-overlay-status')
    await expect(status).toContainText(active ? '区域定位点 1 个' : '区域定位点 未配置')
    await expect(status).toContainText(active ? '灾害分区 0 个' : '灾害分区 未配置')
  }
})

test('热海案例缺版本时保持原路由和明确重试入口', async ({ page }) => {
  await page.goto('/map/cases/atami-izusan?version=missing')
  await expect(page).toHaveURL(/\/map\/cases\/atami-izusan\?version=missing/)
  await expect(page.getByTestId('atami-case').getByRole('heading', { name: '热海伊豆山泥石流' })).toBeVisible()
  await expect(page.getByRole('heading', { name: '三维案例暂不可用' })).toBeVisible()
  await expect(page.getByRole('button', { name: '重新读取' })).toBeVisible()
})

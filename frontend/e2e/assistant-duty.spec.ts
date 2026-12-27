import { expect, test, type Page } from '@playwright/test'

// 本地联调仅查询台账和在线状态。默认用固定响应，避免 CI 依赖具体值班数据。
const live = process.env.AEGIS_ASSISTANT_LIVE === '1'
const shot = async (page: Page, name: string) => {
  if (live) await page.screenshot({ path: '../.tmp-verify/assistant-audit/' + name + '.png', animations: 'disabled' })
}
const question = '有哪些待确认的红橙告警'

async function setup(page: Page) {
  if (live) return
  const warning = {
    warning_id: 'wrn_4123456789abcdef0123', title: '泥石流红色预警', created_at: '2026-11-21T09:23:56Z',
    level: 1, region_code: '540121', status: 'raised', alert_id: 'alt_0123456789abcdef', drill: true, source: 'drill',
  }
  await page.route('**/api/v1/alerts?**', route => route.fulfill({ json: { items: [warning], count: 1 } }))
  await page.route('**/api/v1/assistant/capabilities', route => route.fulfill({ json: {
    llm_configured: false, actions: [
      { action: 'warning.pending', title: '待确认告警', example: question },
      { action: 'warning.explain', title: '解读预警', example: '解释预警 wrn_00112233445566778899' },
      { action: 'research.query', title: '研究进展', example: '查询最近的多智能体研究任务' },
    ].map(spec => ({ ...spec, domain: 'query', allowed: true, needs_confirm: false })),
  } }))
  await page.route('**/api/v1/assistant/chat', route => {
    const session_id = 'as_duty'
    const events = [
      { type: 'meta', session_id, actions: [], llm_configured: false },
      { type: 'intent', action: 'warning.pending', args: { limit: 5 }, decided_by: 'rules', note: '', confidence: 1 },
      { type: 'result', action: 'warning.pending', as_of: '2026-11-21T12:00:00Z', count: 1, total: 1,
        source_counts: { drill: 1, field: 0, unverified: 0, replay: 0 }, items: [{ ...warning, scope: 'drill', risk_level: 1, title_zh: warning.title }] },
      { type: 'answer', text: '现场 0 条、演练 1 条。' },
      { type: 'done', session_id, rejected_count: 0, latency_ms: 4 },
    ]
    return route.fulfill({ contentType: 'text/event-stream', body: events.map(f => 'data: ' + JSON.stringify(f) + '\n\n').join('') })
  })
}

for (const [width, height] of [[1440, 900], [960, 800], [390, 844], [320, 640]]) {
  test('助手值班查询、席位和面板 @' + width, async ({ page }) => {
    await setup(page)
    const requests: string[] = []
    page.on('request', r => { if (r.url().endsWith('/assistant/chat')) requests.push(r.postDataJSON().message) })
    await page.setViewportSize({ width, height })
    await page.goto('/assistant')
    const get = (id: string) => page.getByTestId(id)
    await expect(get('action-warning.pending')).toBeVisible()
    await expect(get('timeline-empty')).toContainText('条演练告警待确认')
    await expect(get('send')).toBeInViewport({ ratio: 1 })
    await page.evaluate(() => document.fonts.ready)
    await shot(page, 'assistant-' + width)
    await expect(get('action-research.query')).toBeInViewport({ ratio: 0.98 })
    expect(await get('assistant-desk').evaluate(el => el.scrollWidth - el.clientWidth)).toBeLessThanOrEqual(1)
    if (width > 720) {
      await get('expand-alerts').click()
      await expect(get('handling-pane')).toBeHidden()
      await get('expand-alerts').press('Escape')
      await expect(get('handling-pane')).toBeVisible()
      await get('expand-handling').click()
      await expect(get('alerts-pane')).toBeHidden()
    }
    await get('open-seat').click()
    await expect(get('alert-seat')).toBeFocused()
    await get('seat-settings').click()
    if (live) {
      const rows = await (await page.request.get('/api/v1/alerts?open_only=true&limit=200')).json()
      const selected = rows.items[1] ?? rows.items[0]
      const title = get('alert-tasks').nth(rows.items.length > 1 ? 1 : 0)
      await expect(title).toHaveAccessibleName(selected.title + '，查看关联任务')
      await title.click()
      await expect(get('space-select')).toHaveValue(selected.warning_id)
      await expect(get('space-warning-context')).toContainText(selected.title)
      if (width <= 720) await get('dock-toggle-alerts').click()
    }
    if (width <= 720) {
      await get('dock-toggle-alerts').click()
    } else {
      await get(live ? 'expand-handling' : 'expand-alerts').click()
    }
    await get('action-warning.pending').click()
    await expect(get('field-message')).toHaveValue(question)
    expect(requests).toHaveLength(0)
    await get('send').click()
    await expect(get('frame-answer')).toContainText('演练')
    await expect(get('assistant-result').first()).toContainText('演练')
    await expect(get('assistant-result').first().getByText(/处置详情/).first()).toBeVisible()
    await expect(get('pending-summary')).toContainText('现场')
    await expect(get('pending-summary')).toContainText('北京时间')
    await expect(get('pending-summary')).toBeInViewport({ ratio: 0.95 })
    if (width === 1440) await expect(get('assistant-result').first()).toBeInViewport({ ratio: 0.99 })
    await shot(page, 'pending-' + width)
    if (width <= 720) {
      await get('jump-results').click()
      await expect(get('result-tasks').first()).toBeInViewport({ ratio: 0.99 })
      await expect(page.locator('ol.result__rows').first()).toBeFocused()
      await shot(page, 'rows-' + width)
    }
    if (live) {
      const more = get('more-pending')
      if (await more.count()) {
        await more.click()
        await expect(get('field-message')).toHaveValue(/^最近 [0-9]+ 条 待确认红橙告警$/)
        await get('field-message').fill('')
      }
      const first = get('assistant-result').first().getByText(/处置详情/).first()
      const warning = new URL(await first.getAttribute('href') ?? '', page.url()).searchParams.get('warning')
      await get('result-tasks').first().click()
      await expect(get('handling-bar')).toBeVisible()
      await expect(get('handling-bar')).toBeFocused()
      await expect(get('space-select')).toHaveValue(warning!)
      if (width <= 720) await get('return-to-chat').click()
    }
    await get('assistant-result').first().getByRole('button', { name: /^解读/ }).first().click()
    await expect(get('field-message')).toHaveValue(/^解释预警 wrn_/)
    expect(requests).toEqual([question])
    await page.reload()
    await expect(get('frame-answer')).toContainText('演练')
    await expect(get('send')).toBeInViewport({ ratio: 1 })
    if (width === 1440) {
      await get('theme-light').click()
      await expect(page.locator('html')).toHaveAttribute('data-theme', 'light')
      await shot(page, 'light-' + width)
    }
  })
}

test('助手抽屉打开后可以直接选择研究查询，收起再打开保留草稿', async ({ page }) => {
  await setup(page)
  await page.goto('/warnings')
  const dock = page.getByTestId('assistant-dock')
  await dock.click()
  const drawer = page.getByTestId('assistant-drawer')
  await expect(drawer.getByTestId('action-research.query')).toBeVisible()
  await shot(page, 'drawer')
  await expect(drawer.getByTestId('action-research.query')).toBeInViewport({ ratio: 0.98 })
  await drawer.getByTestId('action-research.query').click()
  const draft = drawer.getByTestId('field-message')
  await expect(draft).toHaveValue(/研究/)
  await draft.press('Escape')
  await expect(drawer).not.toHaveClass(/is-open/)
  await dock.click()
  await expect(draft).toHaveValue(/研究/)
})


test('从助手查询在线智能体和研究进度，打开研究工作区', async ({ page }) => {
  test.skip(!live, '在已启用研究和智能体注册表的本机联调环境执行')
  await page.goto('/assistant')
  const get = (id: string) => page.getByTestId(id)
  await get('action-agent.list').click()
  await expect(get('field-message')).toHaveValue('现在有哪些在线智能体')
  await get('send').click()
  await expect(get('frame-answer')).toContainText(/在线智能体 \d+ 个/)
  await expect(get('assistant-result').first()).toContainText('在线')
  await get('reopen-shortcuts').click()
  await get('action-research.query').click()
  await expect(get('field-message')).toHaveValue('查询最近的多智能体研究任务')
  await get('send').click()
  const receipt = get('research-receipt')
  await expect(receipt).toBeVisible()
  await shot(page, 'research')
  await receipt.getByRole('link').first().click()
  await expect(page).toHaveURL(/workflow\?mode=research/)
})

test('从查询结果进入预警，再由抽屉转到整页保留预警编号和未发送草稿', async ({ page }) => {
  await setup(page)
  const sent: string[] = []
  page.on('request', request => {
    if (request.url().endsWith('/assistant/chat')) sent.push(request.postDataJSON().message)
  })
  await page.setViewportSize({ width: 1440, height: 900 })
  await page.goto('/assistant')
  const get = (id: string) => page.getByTestId(id)
  await get('action-warning.pending').click()
  await get('send').click()
  const first = get('assistant-result').first().getByText(/处置详情/).first()
  await first.click()
  await expect(page).toHaveURL(/warnings\?warning=wrn_[0-9a-f]+#handling/)
  const id = new URL(page.url()).searchParams.get('warning')!
  await get('assistant-dock').click()
  await expect(get('context-question')).toContainText(id)
  await get('field-message').fill('保留自己的问题')
  await get('context-question').click()
  await expect(get('field-message')).toHaveValue('保留自己的问题')
  await get('replace-draft').click()
  await expect(get('field-message')).toHaveValue('解释预警 ' + id)
  await shot(page, 'linked-drawer')
  await get('expand-assistant').click()
  await expect(page).toHaveURL('/assistant?warning=' + id)
  await expect(get('context-question')).toContainText(id)
  await expect(get('field-message')).toHaveValue('解释预警 ' + id)
  expect(sent).toEqual([question])
})

test('展开当前台账的更多记录和处理过程，不重复翻页或提交处置', async ({ page }) => {
  test.skip(!live, '要求本机存在超过五条的演练待确认样本')
  await page.setViewportSize({ width: 1440, height: 900 })
  await page.goto('/assistant')
  const get = (id: string) => page.getByTestId(id)
  await get('welcome-pending').click()
  await expect(get('alert-stack')).toBeFocused()
  await expect(get('alert-stack')).toContainText('待确认告警')
  await get('action-warning.pending').click()
  await get('send').click()
  await expect(get('pending-summary')).toBeVisible()
  await expect(get('result-tasks')).toHaveCount(5)
  await get('more-pending').click()
  const prompt = await get('field-message').inputValue()
  expect(prompt).toMatch(/^最近 [1-9]\d? 条 待确认红橙告警$/)
  const limit = Number(prompt.split(' ')[1])
  await get('send').click()
  await expect(get('pending-summary')).toHaveCount(2)
  const result = get('assistant-result').last()
  const next = result.getByRole('button', { name: '下一页' })
  await next.click()
  await expect(result.getByRole('button', { name: /^查看第 6 条/ })).toBeVisible()
  await expect(result.getByRole('navigation')).toContainText('6–' + Math.min(limit, 10) + ' / ' + limit)
  await page.locator('details.process summary').last().click()
  await expect(get('frame-result')).toContainText('共 ' + limit + ' 条')
  await expect(get('frame-result').locator('pre')).toHaveCount(0)
  await expect(get('frame-result')).toBeInViewport({ ratio: 0.99 })
  await shot(page, 'process')
  await get('toggle-raw').click()
  await expect(get('frame-result').locator('pre')).toContainText('"source_counts"')
})

test('断流后可保护新草稿、找回并按原幂等键重试', async ({ page }) => {
  await setup(page)
  const requests: { message: string; idempotency_key: string }[] = []
  let interrupt!: () => void
  const gate = new Promise<void>(resolve => { interrupt = resolve })
  await page.route('**/api/v1/assistant/chat', async route => {
    requests.push(route.request().postDataJSON())
    const session_id = 'as_retry'
    const frames: Record<string, unknown>[] = [{ type: 'meta', session_id, actions: [], llm_configured: false, stream_version: 1 }]
    if (requests.length === 1) await gate
    else frames.push({ type: 'answer', text: '本轮已恢复' }, { type: 'done', session_id, rejected_count: 0, latency_ms: 10 })
    await route.fulfill({ contentType: 'text/event-stream', body: frames.map(f => 'data: ' + JSON.stringify(f) + '\n\n').join('') })
  })
  await page.setViewportSize({ width: 390, height: 844 })
  await page.goto('/assistant')
  const get = (id: string) => page.getByTestId(id)
  await get('action-warning.pending').click()
  await get('send').click()
  await expect.poll(() => requests.length).toBe(1)
  await get('field-message').fill('下一条草稿')
  interrupt()
  await expect(get('retry-stream')).toHaveText('找回原问题')
  await get('retry-stream').click()
  await expect(get('field-message')).toHaveValue('下一条草稿')
  await get('replace-draft').click()
  await expect(get('field-message')).toHaveValue(question)
  await expect(get('retry-stream')).toHaveText('重试原问题')
  expect(requests).toHaveLength(1)
  await get('retry-stream').click()
  await expect(get('frame-answer')).toContainText('本轮已恢复')
  await expect(get('stream-error')).toHaveCount(0)
  expect(requests).toHaveLength(2)
  expect(requests[0].idempotency_key).toBeTruthy()
  expect(requests[1].idempotency_key).toBe(requests[0].idempotency_key)
})

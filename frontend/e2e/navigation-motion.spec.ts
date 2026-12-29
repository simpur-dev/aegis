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

test('手机底栏高亮包住图文，切换断点后重定位', async ({ page }, info) => {
  await page.setViewportSize({ width: 390, height: 844 })
  await page.goto('/monitor#drill')
  await expect(page).toHaveURL(/\/monitor#drill$/)
  await expect(page.getByTestId('drill-workspace')).toBeVisible()
  const mobile = page.getByTestId('mobile-nav')
  await aligned(mobile)
  await page.getByTestId('theme-dark').click()
  await page.screenshot({ path: info.outputPath('drill-390.png'), animations: 'disabled' })
  await page.getByTestId('mobile-nav-data').click()
  await expect(page.getByTestId('mobile-nav-data')).toHaveAttribute('aria-current', 'page')
  await aligned(mobile)
  await page.getByTestId('theme-light').click()
  await page.screenshot({ path: info.outputPath('data-day.png'), animations: 'disabled' })
  await page.setViewportSize({ width: 1220, height: 800 })
  await aligned(page.locator('.topnav'))
  await page.setViewportSize({ width: 320, height: 640 })
  await aligned(mobile)
  await page.getByTestId('mobile-assistant').click()
  await expect(page).toHaveURL(/\/assistant/)
  await expect(mobile.locator('.tab-glider')).toBeHidden()
})

test('手机底栏横滑只在松手时提交，滑出取消，切换编排可保留草稿', async ({ page }, info) => {
  await page.setViewportSize({ width: 430, height: 932 })
  await page.route('**/api/**', route => route.request().method() === 'GET' ? route.continue() : route.abort())
  await page.goto('/monitor#drill')
  const nav = page.getByTestId('mobile-nav')
  const group = nav.locator('.mobile-nav__group')
  const lens = group.locator('.tab-glider')
  const research = page.getByTestId('mobile-nav-research')
  await aligned(nav)
  const centers = await group.getByRole('link').evaluateAll(links => links.map(link => {
    const box = link.getBoundingClientRect()
    return { x: box.x + box.width / 2, y: box.y + box.height / 2 }
  }))
  const [a, b, c] = centers
  await page.mouse.move(a.x, a.y)
  await page.mouse.down()
  await page.mouse.move(b.x + 12, b.y, { steps: 8 })
  await expect(group).toHaveAttribute('data-scrubbing', '')
  await expect(research).toHaveAttribute('data-glide-active', '')
  await expect(nav.getByRole('link', { name: '值班处置' })).toHaveAttribute('aria-current', 'location')
  await expect(page).toHaveURL(/monitor#drill/)
  const box = (await lens.boundingBox())!
  expect(Math.abs(box.x + box.width / 2 - b.x - 12)).toBeLessThan(2)
  await page.screenshot({ path: info.outputPath('drag-430.png') })
  await page.mouse.move(b.x, b.y - 125)
  await page.mouse.up()
  await expect(page).toHaveURL(/monitor#drill/)
  await aligned(nav)
  await page.mouse.move(a.x, a.y)
  await page.mouse.down()
  await page.mouse.move(b.x, b.y, { steps: 8 })
  await page.mouse.up()
  await expect(page).toHaveURL(/workflow$/)
  await aligned(nav)
  await expect(page.getByTestId('editor-header')).toBeVisible()
  await page.screenshot({ path: info.outputPath('research-430.png'), animations: 'disabled' })
  const name = page.getByLabel('流程名称')
  await name.fill('横滑暂留测试')
  await name.blur()
  await page.mouse.move(b.x, b.y)
  await page.mouse.down()
  await page.mouse.move(c.x, c.y, { steps: 6 })
  await page.mouse.up()
  await page.getByRole('button', { name: '取消，先回去保存' }).click()
  await expect(research).toHaveAttribute('data-glide-active', '')
  await aligned(nav)
  await expect(name).toHaveValue('横滑暂留测试')
  await expect(page).toHaveURL(/workflow$/)
  await page.getByTestId('mobile-assistant').click()
  await page.getByRole('button', { name: '取消，先回去保存' }).click()
  await expect(name).toHaveValue('横滑暂留测试')
  await aligned(nav)
})

test.describe('底栏触屏交互', () => {
  test.use({ hasTouch: true, isMobile: true, viewport: { width: 390, height: 844 } })

  test('触摸滑动、减少动态效果、告警抽屉避让和助手上下文', async ({ page }, info) => {
    const warning = 'wrn_4123456789abcdef0123'
    await page.route('**/api/v1/alerts?**', route => route.fulfill({ json: {
      count: 1, items: [{ alert_id: 'alt_0123456789abcdef', warning_id: warning, status: 'raised', level: 1,
        title: '测试告警', region_code: '540121', drill: true, source: 'drill', created_at: '2026-11-21T09:23:56Z' }],
    } }))
    await page.goto('/monitor#drill')
    const nav = page.getByTestId('mobile-nav')
    await aligned(nav)
    await page.getByTestId('pending-alert-entry').tap()
    const drawer = page.getByTestId('assistant-drawer')
    await expect(drawer).toHaveClass(/is-open/)
    const box = (await drawer.boundingBox())!
    expect(box.y + box.height).toBeCloseTo((await nav.boundingBox())!.y, 0)
    await page.getByTestId('mobile-nav-data').tap()
    await expect(drawer).not.toHaveClass(/is-open/)
    await expect(page).toHaveURL(/data-processing$/)
    await aligned(nav)
    await page.emulateMedia({ reducedMotion: 'reduce' })
    const session = await page.context().newCDPSession(page)
    const touch = (type: 'touchStart' | 'touchMove' | 'touchEnd' | 'touchCancel', x?: number) =>
      session.send('Input.dispatchTouchEvent', { type, touchPoints: x == null ? [] : [{ x, y }] })
    const data = (await page.getByTestId('mobile-nav-data').boundingBox())!
    const y = data.y + data.height / 2
    const x = data.x + data.width / 2
    await touch('touchStart', x)
    await touch('touchMove', x - data.width)
    await expect(nav.locator('.mobile-nav__group')).toHaveAttribute('data-scrubbing', '')
    await touch('touchCancel')
    await expect(page).toHaveURL(/data-processing$/)
    await aligned(nav)
    await touch('touchStart', x)
    await touch('touchMove', x - data.width * .4)
    await touch('touchMove', x - data.width)
    await expect(page.getByTestId('mobile-nav-research')).toHaveAttribute('data-glide-active', '')
    await touch('touchEnd')
    await expect(page).toHaveURL(/workflow$/)
    await aligned(nav)
    expect(await nav.evaluate(el => el.getAnimations({ subtree: true }).length)).toBe(0)
    await page.goto('/data-processing?warning=' + warning)
    const assistant = page.getByTestId('mobile-assistant')
    await expect(assistant).toHaveAttribute('href', '/assistant?warning=' + warning)
    await assistant.tap()
    await expect(page).toHaveURL('/assistant?warning=' + warning)
    await expect(assistant).toHaveAttribute('aria-current', 'page')
    await expect(page.getByTestId('send')).toBeInViewport({ ratio: .99 })
    await page.screenshot({ path: info.outputPath('assistant-390.png'), animations: 'disabled' })
  })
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

function linkedDraft(name: string) {
  const lineage = 'wf_aaaaaaaaaaaa'
  const document = {
    schema_version: 1, lineage_id: lineage, name, description: '',
    nodes: [{
      node_id: 'start', type: 'start', name: '开始', config: { variables: [] },
      sla_ms: 5000, timeout_ms: 5000, on_failure: 'retry', retry: { max_attempts: 1, backoff_ms: 200 },
    }],
    edges: [], layout: { positions: {}, viewport: null, notes: [] },
  }
  return { lineage_id: lineage, base_workflow_id: null, updated_at: '2026-01-02T03:04:05Z', revision: 1, document }
}

for (const edited of [false, true]) {
  test(`编排断网打开草稿链接，${edited ? '开始本地编辑后不再接管画布' : '保留编号并可直接重试'}`, async ({ page }) => {
    const draft = linkedDraft('已保存的编排')
    let attempts = 0
    await page.route('**/api/v1/workflow/**', route => {
      const request = route.request()
      if (request.method() !== 'GET') return route.abort()
      if (request.url().endsWith('/draft')) {
        attempts++
        if (attempts === 1) return route.fulfill({ status: 503, body: '' })
        return route.fulfill({ json: draft })
      }
      return route.fulfill({ json: { count: 0, items: [] } })
    })
    await page.goto('/workflow?lineage=' + draft.lineage_id)
    const banner = page.getByTestId('catalog-retry')
    const name = page.getByRole('textbox', { name: '流程名称' })
    await expect(banner).toContainText('关联草稿')
    await expect(page.locator('.ed-head__save')).toHaveText('未加载')
    await expect(page).toHaveURL(new RegExp('lineage=' + draft.lineage_id))
    if (edited) {
      await name.fill('临时编辑中的画布')
      await name.blur()
      await expect(banner).toBeHidden()
      await page.evaluate(() => window.dispatchEvent(new Event('online')))
      await expect(name).toHaveValue('临时编辑中的画布')
      expect(attempts).toBe(1)
    } else {
      await banner.getByRole('button', { name: '重试' }).click()
      await expect(name).toHaveValue(draft.document.name)
      await expect(page.locator('.wf-node')).toHaveCount(1)
      await expect(banner).toBeHidden()
      expect(attempts).toBe(2)
    }
  })
}

test('编排断网合并提示，恢复后仅重读失败的目录，保留画布供手动重试', async ({ page }, info) => {
  const draft = linkedDraft('未命名防控链路')
  const lineage = draft.lineage_id
  let offline = true
  const reads = new Set<string>()
  const writes: string[] = []
  // 所有写入在浏览器内截获，禁止触碰运行中的真实台账。
  await page.route('**/api/v1/workflow/**', async route => {
    const request = route.request()
    const path = new URL(request.url()).pathname.split('/').pop()!
    if (request.method() === 'GET') {
      if (offline) return route.abort('internetdisconnected')
      reads.add(path)
      return route.fulfill({ json: { count: 0, items: [] } })
    }
    writes.push(request.method())
    if (offline) return route.abort('internetdisconnected')
    const body = request.postDataJSON()
    if (path === 'lineages' && request.method() === 'POST') {
      return route.fulfill({ json: linkedDraft(body.name) })
    }
    if (path === 'draft' && request.method() === 'PUT') {
      expect(body.base_revision).toBe(1)
      expect(body.document.nodes).toHaveLength(1)
      return route.fulfill({ json: { ...draft, revision: 2, document: body.document } })
    }
    return route.abort()
  })
  await page.setViewportSize({ width: 900, height: 850 })
  await page.goto('/workflow')
  const banner = page.getByTestId('catalog-retry')
  await expect(banner).toContainText('节点目录、定义列表、实例列表')
  await page.getByTestId('toolbar-add').click()
  await page.getByPlaceholder('搜索节点').fill('开始')
  await page.locator('.block-selector__row').filter({ hasText: '开始' }).first().click()
  await expect(page.locator('.wf-node')).toHaveCount(1)
  await expect(banner).toContainText('草稿未保存')
  await expect(page.locator('.ed-banner.is-bad')).toHaveCount(1)
  await expect(page.locator('.ed-banners')).not.toContainText('Network Error')
  const retry = banner.getByRole('button', { name: '重试保存' })
  await expect(retry).toBeEnabled()
  await page.screenshot({ path: info.outputPath('recovery.png') })
  expect(writes).toEqual(['POST'])
  offline = false
  await page.evaluate(() => window.dispatchEvent(new Event('online')))
  await expect(banner).not.toContainText('无法同步')
  await expect(retry).toBeEnabled()
  expect([...reads].sort()).toEqual(['definitions', 'instances', 'node-types'])
  expect(writes).toEqual(['POST'])
  await retry.click()
  await expect(banner).toBeHidden()
  await expect(page.getByText('已保存', { exact: true })).toBeVisible()
  await expect(page).toHaveURL(new RegExp('lineage=' + lineage))
  await expect(page.locator('.wf-node')).toHaveCount(1)
  expect(writes).toEqual(['POST', 'POST', 'PUT'])
})

test('工作流库可继续未发布草稿，本机只存摘要，移除记录不删除服务器内容', async ({ page }, info) => {
  const draft = linkedDraft('雨情联动草稿')
  const writes: string[] = []
  await page.route('**/api/v1/workflow/**', route => {
    const request = route.request()
    if (request.method() !== 'GET') {
      writes.push(request.method())
      return route.abort()
    }
    if (request.url().endsWith('/draft')) return route.fulfill({ json: draft })
    return route.fulfill({ json: { count: 0, items: [] } })
  })
  await page.setViewportSize({ width: 390, height: 844 })
  await page.goto('/workflow?lineage=' + draft.lineage_id)
  await expect(page.getByLabel('流程名称')).toHaveValue(draft.document.name)
  await page.goto('/workflow')
  const resume = page.getByTestId('resume-draft')
  await expect(resume).toContainText(draft.document.name)
  const fields = await page.evaluate(() => {
    const key = Object.keys(localStorage).find(k => k.startsWith('aegis.workflow.recent.v1.'))
    return key ? Object.keys(JSON.parse(localStorage.getItem(key) ?? '[]')[0]).sort() : []
  })
  expect(fields).toEqual(['id', 'name', 'nodes', 'revision', 'updatedAt'])
  await expect(resume).toBeInViewport({ ratio: 1 })
  await page.screenshot({ path: info.outputPath('resume-mobile.png') })
  await resume.click()
  await expect(page).toHaveURL(new RegExp('lineage=' + draft.lineage_id))
  await expect(page.locator('.wf-node')).toHaveCount(1)
  await page.getByTestId('mode-research').click()
  await expect(page).toHaveURL(/mode=research/)
  await page.getByTestId('mode-generic').click()
  await expect(page).toHaveURL(new RegExp('lineage=' + draft.lineage_id))
  await page.goto('/workflow?mode=research')
  const shortcut = page.getByRole('button', { name: '继续草稿 ' + draft.document.name })
  await expect(shortcut).toBeInViewport({ ratio: 1 })
  await shortcut.click()
  await expect(page).toHaveURL(new RegExp('lineage=' + draft.lineage_id))
  await expect(page).not.toHaveURL(/mode=research/)
  await expect(page.locator('.wf-node')).toHaveCount(1)
  await page.getByTestId('header-def').click()
  await page.getByRole('button', { name: '从最近列表移除 ' + draft.document.name }).click()
  await page.goto('/workflow')
  await expect(page.getByTestId('workflow-canvas')).toBeVisible()
  await expect(resume).toBeHidden()
  expect(writes).toEqual([])
})

test('编排离开可保存并继续，写失败保留当前画布并支持重试', async ({ page }, info) => {
  const original = linkedDraft('研判流程')
  let modified = ''
  let fail = true
  await page.route('**/api/v1/workflow/**', route => {
    const request = route.request()
    if (request.method() === 'PUT' && request.url().endsWith('/draft')) {
      if (fail) return route.fulfill({ status: 503, body: '' })
      const { document } = request.postDataJSON()
      modified = document.name
      return route.fulfill({ json: { ...original, revision: 2, document } })
    }
    if (request.method() !== 'GET') return route.abort()
    if (request.url().endsWith('/draft')) return route.fulfill({ json: original })
    return route.fulfill({ json: { count: 0, items: [] } })
  })
  await page.goto('/workflow?lineage=' + original.lineage_id)
  const name = page.getByLabel('流程名称')
  await expect(name).toHaveValue(original.document.name)
  await name.fill('降水研判流程')
  await name.blur()
  await page.getByRole('link', { name: '返回态势总览' }).click()
  const modal = page.getByRole('dialog')
  await modal.getByRole('button', { name: '保存并继续' }).click()
  await expect(modal.getByRole('alert')).toContainText('保存失败')
  await expect(name).toHaveValue('降水研判流程')
  await expect(page).toHaveURL(/workflow\?lineage=/)
  await page.screenshot({ path: info.outputPath('save-failed.png') })
  fail = false
  await modal.getByRole('button', { name: '重试保存' }).click()
  await expect(page).toHaveURL(/dashboard/)
  expect(modified).toBe('降水研判流程')
})

test('编排节点避开右栏，参数错误可定位，执行设置按需展开', async ({ page }, info) => {
  await page.setViewportSize({ width: 900, height: 850 })
  await page.route('**/api/v1/workflow/**', route =>
    route.request().method() === 'GET' ? route.fulfill({ json: { count: 0, items: [] } }) : route.abort())
  await page.goto('/workflow')
  await page.getByTestId('toolbar-add').click()
  await page.getByPlaceholder('搜索节点').fill('数据接入')
  await page.locator('.block-selector__row').filter({ hasText: '数据接入' }).first().click()
  const panel = page.getByTestId('editor-panel')
  const node = page.locator('.wf-node').first()
  await expect.poll(async () => {
    const card = await node.boundingBox()
    const side = await panel.boundingBox()
    return !!card && !!side && card.x + card.width < side.x
  }).toBe(true)
  await expect(panel.getByLabel('区域编码')).toBeInViewport({ ratio: 1 })
  await expect(panel.getByLabel('SLA（毫秒）')).toBeHidden()
  await page.screenshot({ path: info.outputPath('node-settings.png') })
  await panel.getByText('执行设置', { exact: true }).click()
  await expect(panel.getByLabel('SLA（毫秒）')).toBeVisible()
  await panel.getByText('执行设置', { exact: true }).click()
  await page.getByTestId('toolbar-add').click()
  await page.getByPlaceholder('搜索节点').fill('事件通报')
  await page.locator('.block-selector__row').filter({ hasText: '事件通报' }).first().click()
  const text = panel.getByTestId('field-text').locator('textarea')
  await text.fill('')
  await panel.getByTestId('node-issues').getByRole('button', { name: /通报内容/ }).click()
  await expect(text).toBeFocused()
  await text.fill('区域雨量核对完成')
  await expect(panel.getByTestId('node-issues-clean')).toBeVisible()
  const dock = page.getByTestId('assistant-dock')
  const assistant = panel.getByRole('button', { name: '打开编排助手' })
  await expect(dock).toBeHidden()
  await assistant.click()
  const drawer = page.getByTestId('assistant-drawer')
  await expect(drawer).toBeVisible()
  await drawer.getByRole('button', { name: '收起助手', exact: true }).click()
  await expect(assistant).toBeFocused()
  await expect(text).toHaveValue('区域雨量核对完成')
  await panel.getByTestId('panel-close').click()
  await expect(dock).toBeVisible()
})

test('编排数据接入按需读取，选择区划与指标只产生一步可撤销的编辑', async ({ page }, info) => {
  const row = {
    station_id: 'S-101', region_code: '540121', metric: 'rain_10min', unit: 'mm', quality_flag: 'ok',
    value: 0, source: 'simulator', observed_at: '2026-02-25T04:20:00Z', ingested_at: '2026-02-25T04:20:01Z',
  }
  let queries = 0
  await page.route('**/api/v1/workflow/**', route =>
    route.request().method() === 'GET' ? route.fulfill({ json: { count: 0, items: [] } }) : route.abort())
  await page.route('**/api/v1/telemetry?*', route => {
    queries++
    const items = [
      { ...row, observed_at: '2026-02-25T03:20:00Z', value: 2 }, row,
      { ...row, region_code: '540321', metric: 'snow_water_equivalent_mm' },
      { ...row, region_code: '540321', metric: 'wind_speed_ms', unit: 'm/s' },
      { ...row, region_code: '540221', metric: 'lake_level_m', value: null, quality_flag: 'missing', source: 'replay:example' },
    ]
    return route.fulfill({ json: { count: items.length, items } })
  })
  await page.setViewportSize({ width: 1440, height: 900 })
  await page.goto('/workflow')
  await page.getByTestId('toolbar-add').click()
  await page.getByPlaceholder('搜索节点').fill('数据接入')
  await page.locator('.block-selector__row').filter({ hasText: '数据接入' }).first().click()
  const panel = page.getByTestId('editor-panel')
  await expect(panel.getByLabel('区域编码')).toHaveValue('RG-CHUAN-01')
  await panel.getByLabel('读数上限').fill('70')
  expect(queries).toBe(0)
  await panel.getByRole('button', { name: /从近期读数填入/ }).click()
  const choices = panel.getByRole('group', { name: '近期读数', exact: true })
  await expect(choices.getByRole('button')).toHaveCount(4)
  await expect(choices).toContainText('风速')
  await expect(choices).toContainText('积雪水当量')
  await expect(choices.getByText('0 mm', { exact: true })).toHaveCount(2)
  await panel.getByLabel('筛选近期读数').fill('wind_speed_ms')
  await expect(choices.getByRole('button')).toHaveCount(1)
  await expect(choices).toContainText('风速')
  await panel.getByLabel('筛选近期读数').clear()
  await expect(choices).toContainText('模拟演练')
  await expect(choices).toContainText('缺测')
  await expect(choices).toContainText('历史回放')
  await page.screenshot({ path: info.outputPath('readings.png') })
  await panel.getByLabel('筛选近期读数').fill('湖泊')
  await expect(choices.getByRole('button')).toHaveCount(1)
  await choices.getByRole('button').click()
  await expect(panel.getByLabel('区域编码')).toHaveValue('540221')
  await expect(panel.getByLabel('指标', { exact: true })).toHaveValue('lake_level_m')
  await expect(panel.getByLabel('读数上限')).toHaveValue('70')
  await page.keyboard.press('Control+z')
  await expect(panel.getByLabel('区域编码')).toHaveValue('RG-CHUAN-01')
  await expect(panel.getByLabel('指标', { exact: true })).toHaveValue('rain_10min')
  await expect(panel.getByLabel('读数上限')).toHaveValue('70')
  await page.keyboard.press('Control+y')
  await expect(panel.getByLabel('区域编码')).toHaveValue('540221')
  await expect(panel.getByLabel('指标', { exact: true })).toHaveValue('lake_level_m')
  expect(queries).toBe(1)
})

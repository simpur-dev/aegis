import { test, expect, type Page } from '@playwright/test'

// Fixed mixed-source records exercise states that the historical drill clone cannot cover.
const ids = ['wrn_00000000000000aaaaaa', 'wrn_00000000000000bbbbbb', 'wrn_00000000000000cccccc']
const alerts = ids.map((id, i) => ({
  warning_id: id, alert_id: 'alt_' + id.slice(4), source: ['field', 'drill', 'field'][i], drill: i === 1,
  title: i === 1 ? '演练测试' : '同名预警', region_code: '540121', level: i + 1, status: 'raised',
  created_at: '2026-10-11T10:00:00Z', ack_by: null, assigned_to: null, snooze_until: null,
}))

async function fixture(page: Page) {
  await page.route('**/api/v1/**', route => {
    const url = new URL(route.request().url())
    const id = url.pathname.split('/').at(-1)
    const reply = (json: unknown) => route.fulfill({ json })
    if (url.pathname.endsWith('/access/me')) return reply({ enforced: false, projects: [] })
    if (url.pathname.endsWith('/alerts')) return reply({ count: alerts.length, items: alerts, persistent: true })
    if (url.pathname.endsWith('/spaces')) return reply({ count: 0, items: [], persistent: true })
    if (id && ids.includes(id)) return reply({
      space: { warning_id: id, space_id: id, status: 'open', created_at: alerts[0]!.created_at },
      tasks: [{ task_id: 'task' + id, space_id: id, stu_id: '任务' + id.slice(-6), status: 'pending', version: 1, assignee: null }],
      participants: [], status_counts: { pending: 1 }, tasks_total: 1, persistent: true,
    })
    if (url.pathname.endsWith('/stream')) return route.fulfill({ contentType: 'text/event-stream', body: ': test\n\n' })
    return reply({ count: 0, items: [], actions: [] })
  })
}

test('同名告警按编号联动，来源隔离，待确认不混入低等级记录', async ({ page }) => {
  await fixture(page)
  await page.goto('/warnings#handling')
  const rows = page.locator('[data-warning]')
  await expect(rows).toHaveCount(2)
  await expect(page.getByTestId('space-task')).toContainText('aaaaaa')
  await expect(page.getByRole('link', { name: /地图定位/ })).toHaveAttribute('href', /warning=wrn_0+aaaaaa/)
  await rows.last().click()
  await expect(page.getByTestId('space-task')).toContainText('cccccc')
  await page.getByRole('button', { name: '待确认 1' }).click()
  await expect(rows).toHaveCount(1)
  await expect(page.getByTestId('space-task')).toContainText('aaaaaa')
  await page.getByTestId('source-drill').click()
  await expect(page.getByTestId('space-task')).toContainText('bbbbbb')
  await expect(page.getByRole('link', { name: /地图定位/ })).toHaveCount(0)
  await page.getByRole('button', { name: '认领', exact: true }).click()
  await expect(page.getByTestId('alert-seat')).toBeFocused()
})

for (const width of [320, 390]) test('手机选中后返回原告警并保留筛选 ' + width, async ({ page }) => {
  await page.setViewportSize({ width, height: width === 320 ? 640 : 844 })
  await fixture(page)
  await page.goto('/warnings#handling')
  const rows = page.locator('[data-warning]')
  await expect(rows).toHaveCount(2)
  await page.getByRole('searchbox').fill('cccccc')
  await expect(rows).toHaveCount(1)
  await rows.click()
  await expect(page.getByTestId('space-task')).toContainText('cccccc')
  await expect(page.getByRole('button', { name: '刷新告警与任务' }).locator('svg')).toBeVisible()
  expect(await page.evaluate(() => document.documentElement.scrollWidth)).toBeLessThanOrEqual(width)
  await page.getByRole('button', { name: '告警列表', exact: true }).click()
  await expect(rows).toBeFocused()
  await expect(page.getByRole('searchbox')).toHaveValue('cccccc')
})

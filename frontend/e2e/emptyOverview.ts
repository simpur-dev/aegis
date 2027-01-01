import { expect, type Page } from '@playwright/test'
import type { api } from '../src/api/client'
import type { OverviewWire } from '../src/api/overview'

/** 在 HTTP 边界使用服务端形状，覆盖客户端将 inbox、monitoring、map 解包的过程。 */
export async function stubOverview(page: Page, drills = 0) {
  await page.route('**/api/v1/access/me', route => route.fulfill({ json: { enforced: false, projects: [] } }))
  await page.route('**/api/v1/overview/regions', route => route.fulfill({
    json: { counties: [], source: 'test', archive_available: false, as_of: '2026-11-30' },
  }))
  const asOf = '2026-11-30T10:00:00Z'
  const empty = <T>(data: T) => ({ status: 'empty' as const, as_of: asOf, data })
  const inboxSection = <T>(data: T) => ({ status: drills ? 'ready' as const : 'empty' as const, as_of: asOf, data })
  const counts = { field: 0, drill: 0, replay: 0, unverified: 0 }
  const snapshot = {
    scope: { region_code: null, metric: null, station_id: null, risk_window: 20 },
    generated_at: asOf,
    inbox: inboxSection({
      alerts: inboxSection({ urgent_count: drills, urgent_drill_count: drills, source_counts: { ...counts, drill: drills } }),
      workflows: empty({ waiting_count: 0, source_counts: counts }),
    }),
    risk: empty({ items: [], field_regions_assessed: 0 }),
    monitoring: empty({ stations: [], readings: [], metrics: [], unlocated_count: 0 }),
    map: empty({ features: [], feature_limit: 200, truncated: false, warnings: empty({ items: [] }) }),
  } satisfies OverviewWire
  const agents = { items: [], online: 0, gateway_counters: {} } satisfies Awaited<ReturnType<typeof api.agents>>
  await page.route('**/api/v1/overview', route => route.fulfill({ json: snapshot }))
  await page.route('**/api/v1/agents', route => route.fulfill({ json: agents }))
}

export async function checkEmptyMonitor(page: Page) {
  const monitor = page.locator('#monitor')
  const compact = monitor.locator('.overview-empty:visible')
  const details = monitor.locator('#overview-monitor-details')
  await expect(page.getByTestId('agent-panel-summary')).toHaveText('在线 0 / 0')
  await expect(compact).toHaveCount(1)
  await expect(compact).toContainText('暂无现场监测数据')
  await expect(details).toBeHidden()
  await monitor.getByRole('button', { name: '展开监测' }).click()
  await expect(details.getByRole('link', { name: '查看数据摄取批次' })).toBeVisible()
  await expect(compact).toHaveCount(0)
  await details.getByRole('button', { name: '收起监测' }).click()
  await expect(compact).toHaveCount(1)
  await expect(details).toBeHidden()
}

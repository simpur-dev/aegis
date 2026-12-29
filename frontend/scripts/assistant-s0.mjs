/**
 * S0 browser baseline. Run only against a disposable, local production build
 * with copied data, no model credentials and the telemetry simulator disabled.
 * Usage: node scripts/assistant-s0.mjs http://127.0.0.1:5193 <private-output-dir>
 */
import assert from 'node:assert/strict'
import { existsSync, mkdirSync, writeFileSync, appendFileSync } from 'node:fs'
import { resolve, join } from 'node:path'
import { chromium } from '@playwright/test'

const origin = new URL(process.argv[2])
assert(origin.protocol === 'http:' && origin.hostname === '127.0.0.1' && origin.port)
assert(process.argv[3], 'Supply a private directory for screenshots and measurements')
const out = resolve(process.argv[3])
mkdirSync(out, { recursive: true })
const journal = join(out, 'ui.jsonl')
assert(!existsSync(journal), 'Use a fresh directory so a previous run is not overwritten')
async function read(path) {
  const response = await fetch(new URL(path, origin), { redirect: 'error', signal: AbortSignal.timeout(15000) })
  assert(response.ok, path + ' returned ' + response.status)
  return response.json()
}
const ready = await read('/readyz')
const caps = await read('/api/v1/assistant/capabilities')
assert.equal(caps.llm_configured, false, 'Use a model-free baseline instance')
assert.equal(ready.agent_runtime, 'real')
assert.equal(ready.status, 'ready')
assert.equal((await read('/api/v1/datasets')).storage, 'postgres')
const agentCount = (await read('/api/v1/agents')).online
const inbox = (await read('/api/v1/overview')).inbox.data.alerts.data
const research = (await read('/api/v1/hazards/runs')).runs
const registered = (await read('/api/v1/stations?region_code=540121')).items
const questions = [
  ['在线智能体有几个', 'agent.list', (r) => r.agents.online === agentCount],
  ['目前有哪些现场告警待确认', 'warning.pending', (r) => r.total === inbox.source_counts.field],
  [
    '查询 540121 的站点台账',
    'station.list',
    (r) =>
      Array.isArray(registered) &&
      r.items.length === registered.length &&
      r.items.every((row) => registered.some((it) => it.station_id === row.station_id)),
  ],
  [
    '查询最近的多智能体研究任务',
    'research.query',
    (r) =>
      r.research_runs.length === Math.min(research.length, 5) &&
      r.research_runs.every((row) => research.some((it) => it.run_id === row.run_id)),
  ],
]
const installedEdge = 'C:/Program Files (x86)/Microsoft/Edge/Application/msedge.exe'
const browser = await chromium.launch({
  executablePath: existsSync(chromium.executablePath())
    ? undefined
    : existsSync(installedEdge)
      ? installedEdge
      : undefined,
  args: ['--disable-background-networking', '--host-resolver-rules=MAP * ~NOTFOUND, EXCLUDE 127.0.0.1'],
})
const cases = []
const network = []
const widths = [
  [1440, 900],
  [390, 844],
  [320, 640],
]
const smoke = process.argv.includes('--smoke')
const count = smoke ? questions.length : 100
const percentile = (rows, key, q) => {
  const values = rows
    .map((row) => row[key])
    .filter(Number.isFinite)
    .sort((a, b) => a - b)
  return values.length ? values[Math.ceil(values.length * q) - 1] : null
}
try {
  for (const [width, height] of widths) {
    const context = await browser.newContext({
      viewport: { width, height },
      locale: 'zh-CN',
      timezoneId: 'Asia/Shanghai',
      hasTouch: width < 720,
      isMobile: width < 720,
      serviceWorkers: 'block',
    })
    const page = await context.newPage()
    page.setDefaultTimeout(6000)
    // The browser can discard an SSE response body as soon as the app receives
    // "done" and closes its reader. Read a clone of that same response in-page.
    await page.addInitScript(() => {
      const original = window.fetch.bind(window)
      window.fetch = async (...args) => {
        const response = await original(...args)
        if (new URL(response.url).pathname === '/api/v1/assistant/chat') {
          window.s0.body = response
            .clone()
            .text()
            .catch(() => '')
        }
        return response
      }
    })
    page.on('pageerror', (err) => network.push({ width, error: err.name }))
    page.on('response', (res) => {
      if (res.status() >= 400) network.push({ width, path: new URL(res.url()).pathname, status: res.status() })
    })
    page.on('requestfailed', (req) => {
      if (req.failure()?.errorText !== 'net::ERR_ABORTED')
        network.push({ width, path: new URL(req.url()).pathname, reason: req.failure()?.errorText })
    })
    await page.goto(new URL('/assistant', origin).href, { waitUntil: 'domcontentloaded', timeout: 30000 })
    const input = page.getByTestId('field-message')
    await input.waitFor()
    await page.getByTestId('caps-state').waitFor()
    await page.evaluate(() => document.fonts.ready)
    await page.screenshot({ path: join(out, width + '-start.png') })
    for (let i = 0; i < count; i++) {
      const [message, action, validate] = questions[i % questions.length]
      const row = { width, height, seq: i + 1, action, terminal: 'failed', started: new Date().toISOString() }
      try {
        if (i) {
          await page.getByTestId('new-conversation').click()
          await page.getByTestId('confirm-reset').click()
          await page.getByTestId('frame-answer').waitFor({ state: 'detached' })
        }
        await input.fill(message)
        const send = page.getByTestId('send')
        await send.evaluate((button) => {
          window.s0 = {}
          button.addEventListener(
            'click',
            () => {
              const sample = window.s0
              const start = performance.now()
              const visible = (el) => {
                if (!el || !el.innerText.trim()) return false
                const box = el.getBoundingClientRect()
                const x = box.left + box.width / 2,
                  y = box.top + Math.min(box.height / 2, 12)
                return el.contains(document.elementFromPoint(x, y))
              }
              const paint = () => {
                if (sample !== window.s0) return
                const ms = Math.round(performance.now() - start)
                const answer = document.querySelector('[data-testid="frame-answer"]')
                const business = document.querySelectorAll(
                  '.turn__assistant .result__summary, .turn__assistant .research-receipt, [data-testid="frame-answer"] .body, [data-testid="pending-summary"]',
                )
                // A DOM update can precede paint. Require two consecutive visible frames.
                const hasValue = [...business].some(visible)
                if (hasValue && sample.visible && sample.first == null) sample.first = ms
                sample.visible = hasValue
                const complete = hasValue && !!answer && !document.querySelector('[data-testid="stop"]')
                if (complete && sample.ready) {
                  sample.final = ms
                  return
                }
                sample.ready = complete
                if (ms < 5000) requestAnimationFrame(paint)
              }
              requestAnimationFrame(paint)
            },
            { once: true, capture: true },
          )
        })
        const [res] = await Promise.all([
          page.waitForResponse((r) => new URL(r.url()).pathname === '/api/v1/assistant/chat', { timeout: 7000 }),
          send.click(),
        ])
        await page.waitForFunction(() => window.s0.body != null)
        const payload = await page.evaluate(() => window.s0.body)
        const frames = payload
          .split(/\r?\n/)
          .filter((l) => l.startsWith('data:'))
          .map((l) => JSON.parse(l.slice(5)))
        row.events = frames.map((f) => f.type)
        const result = frames.find((f) => f.type === 'result' && f.action === action)
        row.server = frames.at(-1)?.latency_ms
        assert(
          res.ok() &&
            result &&
            frames.at(-1)?.type === 'done' &&
            !row.events.some((t) => ['proposal', 'error', 'rejected'].includes(t)),
          'invalid-stream',
        )
        await page.waitForFunction(() => window.s0.final != null, null, { timeout: 4300 })
        Object.assign(row, await page.evaluate(() => ({ first: window.s0.first, final: window.s0.final })))
        const shown = (await page.locator('.turn__assistant').last().innerText()).replace(/\s/g, '')
        const expected = {
          'agent.list': '在线智能体' + agentCount + '个',
          'warning.pending': '现场' + inbox.source_counts.field + '条',
          'station.list': registered.length ? registered.length + '个站点' : '站',
          'research.query': research.length ? '研究任务' : '暂无后台研究任务',
        }
        row.matched = !!validate(result) && shown.includes(expected[action])
        row.terminal = row.matched ? 'ok' : 'mismatch'
        if (i < questions.length) await page.screenshot({ path: join(out, width + '-' + action + '.png') })
      } catch (err) {
        row.terminal = err.name === 'TimeoutError' ? 'timeout' : 'failed'
        row.reason = (err.message || err.name).split('\n')[0].slice(0, 100)
        if (i < 4) await page.screenshot({ path: join(out, width + '-issue-' + i + '.png') })
      }
      cases.push(row)
      appendFileSync(journal, JSON.stringify(row) + '\n')
      if (i < 4 && row.terminal !== 'ok') console.log(width, action, row.terminal, row.reason, row.events)
    }
    await context.close()
  }
} finally {
  await browser.close()
}
function aggregate(rows) {
  const good = rows.filter((r) => r.terminal === 'ok')
  return {
    sent: rows.length,
    verified: good.length,
    within3s: good.filter((r) => r.final <= 3000).length,
    firstP95: percentile(good, 'first', 0.95),
    visibleP50: percentile(good, 'final', 0.5),
    visibleP95: percentile(good, 'final', 0.95),
    serverP95: percentile(good, 'server', 0.95),
  }
}
const summary = {
  browser: browser.version(),
  measured: 'ms, fresh conversation, warm page; viewport emulation',
  all: aggregate(cases),
  byWidth: Object.fromEntries(widths.map(([w]) => [w, aggregate(cases.filter((r) => r.width === w))])),
  byAction: Object.fromEntries(questions.map(([, name]) => [name, aggregate(cases.filter((r) => r.action === name))])),
  network,
}
writeFileSync(join(out, 'ui.json'), JSON.stringify(summary, null, 2))
console.log(summary)
if (cases.some((x) => x.terminal !== 'ok') || network.length) process.exitCode = 1

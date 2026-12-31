/** Compare S0 tasks in a local production preview with explicit project switching. */
import assert from 'node:assert/strict'
import { appendFileSync, writeFileSync } from 'node:fs'
import { join } from 'node:path'

function observe(button, receipt) {
  window.measurement = {}
  button.addEventListener(
    'click',
    () => {
      const start = performance.now()
      const state = window.measurement
      function visible(el) {
        if (!el || !el.innerText.trim()) return false
        const rect = el.getBoundingClientRect()
        return el.contains(
          document.elementFromPoint(rect.left + rect.width / 2, rect.top + Math.min(rect.height / 2, 12)),
        )
      }
      function paint() {
        if (state !== window.measurement) return
        const ms = Math.round(performance.now() - start)
        const result = document.querySelector('[data-testid=assistant-research-run]')
        const ready = receipt
          ? result?.getAttribute('href')?.includes('run_') &&
            visible(result.querySelector('span')) &&
            [...result.querySelectorAll('small')].some(
              (node) => /^run_[a-f0-9]{16}$/.test(node.innerText) && visible(node),
            )
          : [
              ...document.querySelectorAll(
                '.turn__assistant .result__summary,.turn__assistant .research-receipt,[data-testid=frame-answer] .body,[data-testid=pending-summary]',
              ),
            ].some(visible)
        if (ready && state.visible && state.first == null) state.first = ms
        state.visible = !!ready
        const complete =
          ready &&
          (receipt ||
            (document.querySelector('[data-testid=frame-answer]') && !document.querySelector('[data-testid=stop]')))
        if (complete && state.ready) {
          state.final = ms
          return
        }
        state.ready = !!complete
        if (ms < 30000) requestAnimationFrame(paint)
      }
      requestAnimationFrame(paint)
    },
    { once: true, capture: true },
  )
}

export async function benchmark(browser, origin, params) {
  const rows = []
  const errors = []
  const headers = { 'X-Aegis-Operator': params.operator, 'X-Aegis-Operator-Key': params.key }
  const base = process.env.AEGIS_API_TARGET
  assert.equal(base, 'http://127.0.0.1:57127')
  async function read(path, project = '') {
    const r = await fetch(base + '/api/v1/' + path, {
      redirect: 'error',
      headers: project ? { ...headers, 'X-Aegis-Project': project } : headers,
    })
    assert.ok(r.ok, path)
    return r.json()
  }
  const agents = (await read('agents')).online
  const stations = (await read('stations?region_code=540121')).items
  const pending = (await read('overview')).inbox.data.alerts.data.source_counts.field
  const research = (await read('hazards/runs', 'alpha')).runs.slice(0, 5)
  const sample = [
    ['agent.list', '在线智能体有几个', (r) => r.agents.online === agents],
    ['warning.pending', '目前有哪些现场告警待确认', (r) => r.total === pending],
    [
      'station.list',
      '查询 540121 的站点台账',
      (r) =>
        r.items.length === stations.length &&
        r.items.every((s) => stations.some((item) => item.station_id === s.station_id)),
    ],
    [
      'research.query',
      '查询最近的多智能体研究任务',
      (r) => r.research_runs.length === 5 && r.research_runs.every((v, i) => v.run_id === research[i].run_id),
    ],
    [
      'duty',
      '解释预警 ' + params.warning + '，查询对应处置链路，再查看第2个推演任务，打开清洗批次',
      (r) => r.receipts?.[0]?.batch_id === params.clean,
    ],
    [
      'study',
      '查询波密县历史泥石流研究任务，选择最近两次已完成的同类研究，比较使用的数据集和文献，解释结果差异，再打开存在差异的数据处理记录。',
      (r) => r.receipts?.length === 2,
    ],
  ]
  for (const [width, height] of [
    [1440, 900],
    [390, 844],
    [320, 640],
  ]) {
    const page = await browser.newPage({
      viewport: { width, height },
      locale: 'zh-CN',
      timezoneId: 'Asia/Shanghai',
      hasTouch: width < 720,
      isMobile: width < 720,
      serviceWorkers: 'block',
    })
    const el = (id) => page.locator('[data-testid="' + id + '"]:visible').last()
    await page.route('**/*', (r) => (new URL(r.request().url()).hostname === '127.0.0.1' ? r.continue() : r.abort()))
    page.on('pageerror', (e) => errors.push({ width, error: e.name }))
    page.on('response', (r) => {
      if (r.status() >= 400 && r.url().includes('/api/'))
        errors.push({ width, error: r.status(), path: new URL(r.url()).pathname })
    })
    await page.addInitScript(() => {
      const original = window.fetch.bind(window)
      window.fetch = async (...args) => {
        const response = await original(...args)
        if (new URL(response.url).pathname === '/api/v1/assistant/chat')
          window.measurement.body = response
            .clone()
            .text()
            .catch(() => '')
        return response
      }
    })
    try {
      page.setDefaultTimeout(7000)
      await page.goto(origin + '/assistant', { waitUntil: 'domcontentloaded' })
      await el('access-operator').fill(params.operator)
      await el('access-key').fill(params.key)
      await el('access-login').click()
      await el('access-project').waitFor()
      await page.evaluate(() => document.fonts.ready)
      async function reset() {
        if (await el('new-conversation').isVisible()) {
          await el('new-conversation').click()
          await el('confirm-reset').click()
          await page.getByTestId('frame-answer').first().waitFor({ state: 'detached' })
        }
      }
      for (const [i, [name, question, check]] of sample.entries()) {
        await el('access-project').selectOption(i === 3 ? 'alpha' : i === 5 ? 'paper' : '')
        await el('field-message').waitFor()
        for (let rep = 0; rep < (i < 4 ? 25 : 10); rep++) {
          await reset()
          await el('field-message').fill(question)
          await el('send').evaluate(observe, false)
          await el('send').click()
          await page.waitForFunction(() => window.measurement.final != null, null, { timeout: i < 4 ? 5500 : 31000 })
          const { first, final, body } = await page.evaluate(async () => ({
            ...window.measurement,
            body: await window.measurement.body,
          }))
          const frames = body
            .split(/\r?\n/)
            .filter((line) => line.startsWith('data:'))
            .map((line) => JSON.parse(line.slice(5)))
          assert.ok(frames[0].llm_configured === false && frames.at(-1).type === 'done')
          assert.ok(!frames.some((f) => ['proposal', 'error', 'rejected'].includes(f.type)))
          const result = frames.find((f) => f.type === 'result' && f.action === (i < 4 ? name : 'evidence.inspect'))
          assert.ok(result && check(result), name + ' mismatch')
          const answer = frames.find((f) => f.type === 'answer')
          if (i >= 4) assert.equal(answer.completed_steps, i === 4 ? 4 : 3)
          const shown = (await page.locator('.turn__assistant').last().innerText()).replace(/\s/g, '')
          assert.ok(
            shown.includes(
              [
                '在线智能体' + agents + '个',
                '现场' + pending + '条',
                stations.length ? stations.length + '个站点' : '站',
                '研究任务',
                params.clean.slice(0, 8),
                '定位引用',
              ][i],
            ),
            name + ' display mismatch',
          )
          const row = {
            width,
            name,
            first,
            final,
            server: frames.at(-1).latency_ms,
            pass: i < 4 ? final <= 3000 : first <= 8000 && final <= 30000,
          }
          rows.push(row)
          appendFileSync(join(params.out, 'performance.jsonl'), JSON.stringify(row) + '\n')
        }
      }
      await reset()
      await el('field-message').fill('发起波密县滑坡历史研究，关注资料精度')
      await el('send').click()
      const confirm = page.locator('.proposal [data-testid^="confirm-"]').first()
      await confirm.evaluate(observe, true)
      await confirm.click()
      await page.waitForFunction(() => window.measurement.final != null, null, { timeout: 5500 })
      const final = await page.evaluate(() => window.measurement.final)
      const rid = await el('assistant-research-run').locator('small').filter({ hasText: /^run_/ }).innerText()
      assert.ok((await read('hazards/runs/' + rid, 'paper')).run_id === rid)
      const row = { width, name: 'receipt', final, pass: final <= 3000 }
      rows.push(row)
      appendFileSync(join(params.out, 'performance.jsonl'), JSON.stringify(row) + '\n')
      await page.screenshot({ path: join(params.out, 'accepted-' + width + '.png') })
      console.log('timing completed', width, rows.length)
    } catch (e) {
      await page.screenshot({ path: join(params.out, 'timing-error-' + width + '.png') })
      throw e
    } finally {
      await page.close()
    }
  }
  const summary = {}
  for (const name of new Set(rows.map((r) => r.name))) {
    const selected = rows.filter((r) => r.name === name)
    const p95 = (k) => selected.map((r) => r[k]).sort((a, b) => a - b)[Math.ceil(selected.length * 0.95) - 1]
    summary[name] = {
      n: selected.length,
      firstP95: p95('first'),
      finalP95: p95('final'),
      serverP95: p95('server'),
      pass: selected.filter((r) => r.pass).length,
    }
  }
  const simple = rows.filter((r) => sample.slice(0, 4).some(([name]) => name === r.name))
  const servers = simple.map((r) => r.server).sort((a, b) => a - b)
  const serverP95 = servers[Math.ceil(simple.length * 0.95) - 1]
  const budget = 6.236 * 1.1
  writeFileSync(
    join(params.out, 'performance.json'),
    JSON.stringify(
      { summary, errors, serverP95, budget, withinBudget: serverP95 <= budget, browser: browser.version() },
      null,
      2,
    ),
  )
  assert.ok(!errors.length && rows.length === 363 && rows.every((r) => r.pass), 'S3 latency or browser check failed')
}

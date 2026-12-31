import { createServer, preview } from 'vite'
import { chromium } from '@playwright/test'
import assert from 'node:assert/strict'
import { readFileSync, writeFileSync } from 'node:fs'
import { join } from 'node:path'
const params = JSON.parse(readFileSync(0, 'utf8'))
const api = 'http://127.0.0.1:57128'
const server = { host: '127.0.0.1', port: 57128, strictPort: true, open: false }
// A closed Chromium page must also close Vite's upstream SSE connection.
// Otherwise the verifier keeps the local API and temporary database alive.
assert.equal(process.env.AEGIS_API_TARGET, 'http://127.0.0.1:57127')
const proxy = {
  '/api': {
    target: process.env.AEGIS_API_TARGET,
    changeOrigin: true,
    configure(upstream) {
      upstream.on('proxyRes', (stream, _request, response) => {
        if (stream.complete) return
        if (response.destroyed) stream.destroy()
        else response.once('close', () => stream.destroy())
      })
    },
  },
}
const vite = params.dist
  ? await preview({ build: { outDir: params.dist }, preview: { ...server, proxy }, logLevel: 'error' })
  : await createServer({ server, logLevel: 'error' })
if (!params.dist) await vite.listen()
let browser
try {
  browser = await chromium.launch({ headless: true })
  for (const [width, height] of [
    [1440, 900],
    [390, 844],
  ]) {
    const page = await browser.newPage({
      viewport: { width, height },
      reducedMotion: 'reduce',
      serviceWorkers: 'block',
    })
    const shot = async (name) => {
      await page.waitForTimeout(250)
      await page.screenshot({ path: join(params.out, name + '-' + width + '.png') })
    }
    const vis = (id) => page.locator('[data-testid="' + id + '"]:visible').last()
    page.setDefaultTimeout(14000)
    await page.addInitScript(() => {
      const original = window.fetch.bind(window)
      window.fetch = async (...args) => {
        const response = await original(...args)
        if (new URL(response.url).pathname === '/api/v1/assistant/chat')
          window.latestChat = response.clone().text().catch(() => '')
        return response
      }
    })
    await page.route('**/*', (route) =>
      new URL(route.request().url()).hostname === '127.0.0.1' ? route.continue() : route.abort(),
    )
    page.on('pageerror', (err) => console.log('pageerror', err.message.slice(0, 100)))
    page.on('response', (r) => {
      if (r.status() >= 400) console.log(new URL(r.url()).pathname, r.status())
    })
    try {
      await page.goto(api + '/assistant', { waitUntil: 'domcontentloaded', timeout: 45000 })
      await vis('access-operator').fill(params.operator)
      await vis('access-key').fill(params.key)
      await vis('access-login').click()
      await vis('access-project').waitFor()
      async function send(question) {
        await page.evaluate(() => { window.latestChat = null })
        await vis('field-message').fill(question)
        const res = page.waitForResponse((r) => r.url().endsWith('/assistant/chat'))
        await vis('send').click()
        const response = await res
        if (!response.ok()) throw Error('chat failed')
        await vis('send').waitFor()
        await page.waitForFunction(() => Boolean(window.latestChat))
        return page.evaluate(() => window.latestChat)
      }
      function stream(body) {
        const events = body.split(/\r?\n/).filter((line) => line.startsWith('data:')).map((line) => JSON.parse(line.slice(5)))
        assert.equal(events[0].llm_configured, false)
        assert.equal(events.at(-1).type, 'done')
        return events
      }
      const drillChecks = []
      for (const { question, source, warning, tasks } of params.exercises) {
        const name = 'drill-' + source.record_id.split(':')[1]
        const results = stream(await send(question)).filter(f => f.type === 'result')
        assert.equal(results.length, 1)
        const [answer] = results
        assert.equal(answer.warning_id, warning)
        assert.equal(answer.scope, 'drill')
        assert.equal(answer.duty_check.state, 'ready')
        assert.deepEqual(answer.duty_check.tasks.map(t => t.task_unit_id), tasks)
        const link = page.locator('a[href*="data-processing?warning=' + warning + '"]:visible').last()
        const turn = page.locator('[data-action="warning.explain"]').filter({ has: link }).last()
        await link.waitFor()
        await turn.locator('.duty-status summary').click()
        for (const id of tasks) assert.ok((await turn.innerText()).includes(id))
        await turn.locator('.duty-status button').last().scrollIntoViewIfNeeded()
        await shot(name)
        await link.click()
        const origin = page.locator('.drill-origin:visible')
        await origin.waitFor()
        await origin.locator('summary').click()
        const detail = await origin.innerText()
        for (const value of [source.record_id, source.event_date, source.sha256, warning, '质检通过']) assert.ok(detail.includes(value))
        const clean = page.locator('.archive-summary a[href*="' + source.batch_id + '"]').first()
        const to = new URL(await clean.evaluate(a => a.href))
        assert.equal(to.searchParams.get('batch_version'), source.version)
        assert.equal(to.searchParams.get('step'), 'transform')
        await origin.evaluate(el => el.scrollIntoView({ block: 'center' }))
        await shot(name + '-source')
        await clean.click()
        const steps = page.locator('.run-inspector:visible')
        await steps.locator('.step-body .tool').waitFor()
        assert.ok((await steps.innerText()).includes(source.batch_id.slice(0,8)))
        assert.ok((await steps.locator('.step-body .tool').innerText()).includes('_normalize_rows'))
        assert.ok((await steps.locator('.step-body .metrics').innerText()).includes('拒收'))
        const selectedEvent = steps.locator('.event-sample')
        await selectedEvent.waitFor()
        for (const value of [source.record_id, source.event_date, source.sha256]) assert.ok((await selectedEvent.innerText()).includes(value))
        assert.equal(to.searchParams.get('origin_warning'), warning)
        await selectedEvent.evaluate(el => el.scrollIntoView({ block: 'center' }))
        await shot(name + '-clean')
        await page.goBack()
        await origin.waitFor()
        await page.goBack()
        await link.waitFor()
        assert.ok((await turn.innerText()).includes(tasks[0]) || (await turn.innerText()).includes('未结'))
        drillChecks.push({width, warning, source, tasks, batch:to.pathname + to.search, returned:true})
        if (drillChecks.length === 1) {
          // Preserve the real object; only the browser copy has a mismatched version.
          await link.click()
          await clean.waitFor()
          await page.route('**/api/v1/datasets/nasa-glc/jobs/' + source.batch_id, async route => {
            const response = await route.fetch()
            const job = await response.json()
            job.result.version += '-wrong'
            await route.fulfill({response, json:job})
          }, {times:1})
          await clean.click()
          await page.getByText('原批次编号或版本与处理回执不一致，请返回来源核对。').first().waitFor()
          assert.equal(await selectedEvent.count(), 0)
          await page.goBack()
          await origin.waitFor()
          await page.goBack()
          await link.waitFor()
          drillChecks[0].wrongVersionBlocked = true
        }
      }
      writeFileSync(join(params.out, 'drill-return-' + width + '.json'), JSON.stringify(drillChecks))
      await send('预警 ' + params.warning + ' 为什么触发，还有哪些任务未完成？用的是哪批数据？')
      await page.locator('.duty-status:visible').last().waitFor()
      await page.locator('.duty-status:visible').last().scrollIntoViewIfNeeded()
      await shot('duty')
      await page.locator('a[href*="data-processing?trace"]:visible').first().click()
      await page.locator('.archive-summary:visible').first().waitFor()
      await page.locator('.archive-summary:visible').first().scrollIntoViewIfNeeded()
      await shot('duty-batch')
      const selected = page.locator('.archive-summary a[href*="batch_version"]').first()
      const archived = new URL(await selected.evaluate((a) => a.href)).searchParams
      await selected.click()
      await page.locator('.run-inspector .step-rail:visible').waitFor()
      if (!(await page.locator('.run-inspector').innerText()).includes(archived.get('run').slice(0, 8)))
        throw Error('wrong historical processing receipt')
      await page.goBack()
      await page.locator('.archive-summary:visible').first().waitFor()
      await page.goBack()
      await page.locator('.duty-status:visible').last().waitFor()
      await send('解释预警 ' + params.warning + '，查询对应处置链路，再查看第2个推演任务，打开清洗批次')
      const batchLink = page.locator('[data-action="evidence.inspect"] a[href*="batch_version"]').last()
      await batchLink.waitFor()
      const originalBatch = new URL(await batchLink.evaluate((a) => a.href)).searchParams
      assert.equal(originalBatch.get('run'), params.clean)
      await batchLink.scrollIntoViewIfNeeded()
      await shot('linked-duty')
      await batchLink.click()
      await page.locator('.run-inspector .step-rail:visible').waitFor()
      assert.ok((await page.locator('.run-inspector').innerText()).includes(params.clean.slice(0, 8)))
      await page.goBack()
      await batchLink.waitFor()
      async function transfer(handoff, destination) {
        const question = await handoff.locator('p').innerText()
        const response = page.waitForResponse(r => r.url().endsWith('/assistant/chat'))
        await page.evaluate(() => { window.latestChat = null })
        await handoff.getByRole('button', { name: '切换并查询' }).click()
        const r = await response
        const body = r.request().postDataJSON()
        assert.equal(body.handoff.project_id, destination)
        assert.ok(body.handoff.revision && !body.session_id && !body.region_code && !body.reporter)
        assert.equal(body.message, question)
        assert.ok(r.ok(), String(r.status()))
        await page.waitForFunction(() => Boolean(window.latestChat))
        const events = stream(await page.evaluate(() => window.latestChat))
        assert.ok(!events.some(e => ['proposal','error','rejected'].includes(e.type)))
        await vis('frame-answer').waitFor()
        assert.equal(await vis('access-project').inputValue(), destination ?? '')
        assert.equal(await page.locator('.turn__user:visible').count(), 1)
        return events
      }
      async function followResearch(turn, first) {
        const handoff = turn.getByTestId('project-read')
        await handoff.getByRole('combobox').selectOption('paper')
        const pick = handoff.getByRole('button', { name: '切换并查询' })
        if (first) {
          await vis('field-message').fill('保留草稿')
          assert.ok(await pick.isDisabled())
          await vis('field-message').fill('')
          await handoff.scrollIntoViewIfNeeded()
          await shot('handoff')
        }
        const follow = await transfer(handoff, 'paper')
        const intent = follow.find((event) => event.type === 'intent')
        assert.equal(intent.action, 'research.query')
        // The handoff explicitly writes the original research.query default into the prompt.
        if (width === 1440) assert.deepEqual(intent.args, { limit: 5 })
        await vis('assistant-research-run').waitFor()
        await vis('frame-answer').waitFor()
        const items = page.getByTestId('assistant-research-run')
        assert.equal(await items.count(), first && width === 390 ? 2 : 5)
        if (width === 390) for (const item of await items.allTextContents()) assert.match(item, /波密县.*泥石流/)
        if (first) await shot('after-switch')
        await vis('read-return').click()
        await page.getByTestId('assistant-research-run').first().waitFor({ state: 'detached' })
        await handoff.waitFor()
        assert.equal(await vis('access-project').inputValue(), '')
        await handoff.getByTestId('continued-read').waitFor()
        assert.match(await turn.getByTestId('frame-answer').innerText(), /已在科研项目完成查询/)
        assert.doesNotMatch(await turn.innerText(), /run_[a-f0-9]{16}/)
        if (first) await shot('returned-duty')
        return { action: intent.action, args: intent.args, count: follow.find((f) => f.type === 'result').research_runs.length }
      }
      if (width === 1440) {
        const pairs = []
        const expected = {
          'agent.list': {}, 'metric.report': {}, 'warning.list': { limit: 10 }, 'chain.list': { limit: 8 },
          'station.list': { region_code: '540121', limit: 20 }, 'history.query': { region_code: '540121' }, 'research.query': {},
        }
        for (const [q, a] of params.singles)
          for (const [r, b] of params.singles) {
            if (a === b) continue
            const start = performance.now()
            const question = q + '，并' + r
            const events = stream(await send(question))
            const planned = events.filter((e) => e.type === 'intent').sort((x, y) => x.step_index - y.step_index)
            assert.deepEqual(planned.map((f) => f.action), [a, b])
            for (const f of planned) assert.deepEqual(f.args, expected[f.action])
            const turn = page.locator('.turn:visible').filter({ hasText: question }).last()
            const answer = turn.locator('[data-testid="frame-answer"] .body')
            await answer.waitFor()
            const text = await answer.textContent()
            const denied = [a, b].indexOf('research.query')
            assert.match(text, /^1\. [\s\S]+\n2\. /, question)
            const parts = text.split(/\n2\. /)
            for (const [i, part] of parts.entries()) {
              assert.equal(/^(?:1\. )?未完成/.test(part), denied === i, question + ' ' + part.slice(0, 90))
            }
            if (denied >= 0) {
              assert.match(parts[denied], /权限|身份|科研|项目/)
              assert.equal(await turn.locator('[data-action="research.query"]').count(), 0)
            }
            const cards = await turn
              .getByTestId('assistant-result')
              .evaluateAll((nodes) => nodes.map((node) => [node.dataset.action, node.getAttribute('aria-label')]))
            for (const [action, heading] of cards) {
              assert.ok(heading.startsWith('第 ' + ([a, b].indexOf(action) + 1) + ' 项'), heading)
            }
            const ms = Math.round(performance.now() - start)
            const process = turn.locator('details.process')
            await process.locator('summary').click()
            await process.getByTestId('frame-intent').first().waitFor()
            const intents = await process.getByTestId('frame-intent').allTextContents()
            const results = await process.getByTestId('frame-result').allTextContents()
            assert.equal(intents.length, 2)
            assert.equal(results.length, denied < 0 ? 2 : 1)
            for (const [i, action] of [a, b].entries()) {
              const matches = (line) => line.includes('第 ' + (i + 1) + ' 项') && line.includes(action)
              assert.ok(intents.some(matches), question)
              assert.equal(results.some(matches), i !== denied, question)
            }
            await process.locator('summary').click()
            const follow = denied >= 0 ? await followResearch(turn, !pairs.some((p) => p.restricted)) : undefined
            pairs.push({ question, actions: [a, b], args: planned.map((f) => f.args), restricted: denied >= 0, follow, ms })
          }
        assert.equal(pairs.length, 42)
        writeFileSync(join(params.out, 'pairs.json'), JSON.stringify(pairs, null, 2))
        console.log(
          '42 pairs: completed',
          pairs.filter((p) => !p.restricted).length,
          'permission boundaries',
          pairs.filter((p) => p.restricted).length,
        )
      } else {
        const question = '查询最近的预警，并查询波密最近的泥石流研究任务'
        await send(question)
        await followResearch(page.locator('.turn:visible').filter({ hasText: question }).last(), true)
      }
      await send('查询最近的预警，并查询波密县最近两次泥石流历史研究任务，对比这两次研究的输入和结果，再查看差异回执')
      const multi = page.getByTestId('project-read').filter({hasText:'再查看差异回执'}).last()
      await multi.getByRole('combobox').selectOption('paper')
      const linked = await transfer(multi, 'paper')
      const results = linked.filter(f => f.type === 'result')
      assert.deepEqual(results.map(f => f.action), ['research.query', 'research.query', 'evidence.inspect'])
      assert.deepEqual(results.slice(1).map(f => f.depends_on), [1, 2])
      assert.equal(results[1].comparison.state, 'verified')
      assert.equal(results[2].receipts.length, 2)
      await shot('continued-study')
      await send('查询最近的多智能体研究任务，并查询 540121 的站点台账')
      const back = await transfer(page.getByTestId('project-read').last(), null)
      assert.equal(back.find(f => f.type === 'result').action,'station.list')
      assert.deepEqual(back.find(f => f.type === 'intent').args,{ region_code: '540121', limit: 20 })
      await vis('read-return').click()
      await vis('assistant-research-run').waitFor()
      await page.waitForTimeout(300)
      await send(
        '查询波密县历史泥石流研究任务，选择最近两次已完成的同类研究，比较使用的数据集和文献，解释结果差异，再打开存在差异的数据处理记录。',
      )
      await vis('run-comparison').waitFor()
      const changes = vis('run-comparison').locator('details').filter({ hasText: '输入差异' })
      if (!(await changes.evaluate((node) => node.open))) await changes.locator('summary').click()
      await changes.scrollIntoViewIfNeeded()
      await shot('citations')
      const direct = page.locator('[data-action="evidence.inspect"] a[href*="research_input"]')
      assert.equal(await direct.count(), 2)
      await direct.first().scrollIntoViewIfNeeded()
      await shot('linked-study')
      for (const [i, num] of [25, 14].entries()) {
        await direct.nth(i).click()
        const selected = page.locator('.evidence__selected[open]')
        await selected.waitFor()
        assert.match(await selected.innerText(), new RegExp('第 ' + num + ' 页'))
        assert.ok(
          await selected.locator('p strong').evaluate((el) => {
            const box = el.getBoundingClientRect()
            return el.contains(document.elementFromPoint(box.left + box.width / 2, box.top + box.height / 2))
          }),
          'selected citation hidden',
        )
        if (i === 0) await shot('selected-input')
        await page.goBack()
        await direct.first().waitFor()
      }
      assert.match(await changes.innerText(), /引用段落不同/)
      assert.match(await changes.innerText(), /14/)
      assert.match(await changes.innerText(), /25/)
      const papers = JSON.parse(readFileSync(join(params.out, 'paper-comparisons.json'), 'utf8'))
      const researchChecks = []
      for (const [kind, hazard] of [['debris_flow', '泥石流'], ['avalanche', '雪崩'], ['lake_outburst', '冰湖溃决']]) {
        const question = '查询波密县历史' + hazard + '研究任务，选择最近两次已完成的同类研究，比较使用的数据集和文献，解释结果差异，再打开存在差异的数据处理记录。'
        if (kind !== 'debris_flow') {
          const events = stream(await send(question))
          const compared = events.find(f => f.type === 'result' && f.comparison)
          assert.equal(compared?.comparison.state, 'verified')
        }
        const proof = papers[kind]
        const links = page.locator('[data-action="evidence.inspect"]').last().locator('a[href*="research_input"]')
        const opened = []
        for (const i of [1, 0]) {
          const a = links.nth(1-i)
          const query = new URL(await a.evaluate(el => el.href)).searchParams
          const id = proof.runs[i].run_id
          const number = proof.changes[0].citations[i][0].page
          assert.equal(query.get('research_run'), id)
          assert.ok(query.get('research_batch') && query.get('research_input'))
          await a.click()
          const sample = page.locator('.evidence__selected[open]')
          await sample.waitFor()
          assert.ok((await sample.innerText()).includes('第 ' + number + ' 页'))
          if (i === 1) await shot('paper-' + kind)
          await page.goBack()
          await a.waitFor()
          assert.equal(new URL(await a.evaluate(el => el.href)).searchParams.get('research_run'), id)
          opened.push({id, page:number, batch:query.get('research_batch'), input:query.get('research_input')})
        }
        researchChecks.push({question, kind, opened})
      }
      writeFileSync(join(params.out, 'study-return-' + width + '.json'), JSON.stringify(researchChecks))
      await send('对比八宿县最近两次已完成的崩塌危岩地形研究任务')
      const terrainLink = page.locator('.run:visible').filter({ hasText: '八宿县' }).locator('a[href*="research_batch"]').first()
      await terrainLink.waitFor()
      const terrainRun = new URL(await terrainLink.evaluate((a) => a.href)).searchParams.get('research_run')
      const realTiles = JSON.parse(readFileSync(join(params.out, 'terrain-runs.json'), 'utf8'))[terrainRun]
      assert.equal(realTiles.length, 4)
      await terrainLink.click()
      const window = page.getByLabel('高程处理窗口')
      await window.waitFor()
      assert.match(await window.innerText(), /4 张瓦片/)
      assert.match(await window.innerText(), /窗口完整覆盖/)
      const selectedTile = page.locator('.evidence details').filter({ hasText: 'N30E097.hgt.gz' }).first()
      await selectedTile.locator('summary').click()
      assert.match(await selectedTile.innerText(), /terrain_dem.mosaic/)
      for (const row of realTiles) assert.ok((await vis('run-evidence').textContent()).includes(row.sha256))
      await window.evaluate((el) => el.scrollIntoView({ block: 'start', behavior: 'instant' }))
      await shot('terrain-window')
      await selectedTile.scrollIntoViewIfNeeded()
      await shot('terrain-tile')
      await page.goBack()
      await terrainLink.waitFor()
      await vis('access-project').selectOption('alpha')
      await page.waitForTimeout(300)
      await send('对比波密最近两次已完成的泥石流历史灾害分析研究任务')
      await vis('run-comparison').waitFor()
      await vis('run-comparison').scrollIntoViewIfNeeded()
      await shot('compare')
      if (width === 1440) {
        const details = page.locator('.compare details').first()
        await details.locator('summary').click()
        await details.scrollIntoViewIfNeeded()
        await shot('stages')
      }
      const link = page.locator('a[href*="research_batch"]:visible').first()
      const batch = new URL(await link.evaluate((a) => a.href)).searchParams
      await link.click()
      const details = vis('run-evidence')
      await details.locator('details').first().locator('summary').click()
      await shot('batch')
      if (!(await details.innerText()).includes(batch.get('research_batch'))) throw Error('wrong batch')
      await page.locator('a[href*="mode=research"][href*="run_"]:visible').first().click()
      await page.waitForURL(/workflow/)
      await page
        .getByTestId('current-run-id')
        .filter({ hasText: batch.get('research_run') })
        .first()
        .waitFor({ timeout: 7000 })
      await page.locator('.research__async-report:visible').first().waitFor()
      await shot('return')
      console.log(width, 'roundtrip OK')
    } catch (e) {
      await shot('debug')
      console.log(
        (
          await page
            .locator('.turn__assistant:visible')
            .last()
            .innerText({ timeout: 1000 })
            .catch(() => '')
        ).slice(0, 230),
      )
      throw e
    } finally {
      await page.close()
    }
  }
  if (params.benchmark) {
    const { benchmark } = await import('./assistant-s3-timing.mjs')
    await benchmark(browser, api, params)
  }
} finally {
  await browser?.close()
  if (params.dist) vite.httpServer.closeAllConnections()
  await vite.close()
}
// This process only owns a local preview. All evidence is written synchronously.
// Do not keep the parent waiting for unrelated open proxy keep-alives.
if (params.dist) process.exit(process.exitCode ?? 0)

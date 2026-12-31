/** Isolated S4.3 browser check. Temporary credentials arrive over stdin only. */
import { chromium } from '@playwright/test'
import assert from 'node:assert/strict'
import { readFileSync } from 'node:fs'
import { join } from 'node:path'

const { port, out, operator, key, operations } = JSON.parse(readFileSync(0, 'utf8'))
assert.ok(Number.isInteger(port) && port > 0 && port <= 65535)
const origin = 'http://127.0.0.1:' + port
const browser = await chromium.launch()
try {
  for (const [width, height] of [[1440, 900], [390, 844]]) {
    const page = await browser.newPage({ viewport: { width, height }, reducedMotion: 'reduce', serviceWorkers: 'block' })
    page.setDefaultTimeout(12000)
    const vis = id => page.locator('[data-testid="' + id + '"]:visible').last()
    const shot = name => page.screenshot({ path: join(out, name + '-' + width + '.png') })
    await page.route('**/*', route => new URL(route.request().url()).origin === origin ? route.continue() : route.abort())
    const errors = []
    page.on('pageerror', e => errors.push(e.name))
    try {
      await page.goto(origin + '/assistant', { waitUntil: 'domcontentloaded' })
      await vis('access-operator').fill(operator)
      await vis('access-key').fill(key)
      await vis('access-login').click()
      await vis('access-project').waitFor()
      async function send(question) {
        const expected = page.waitForResponse(r => r.url().endsWith('/assistant/chat'))
        const past = await page.getByTestId('frame-answer').count()
        await vis('field-message').fill(question)
        await vis('send').click()
        const res = await expected
        assert.equal(res.status(), 200)
        await page.getByTestId('frame-answer').nth(past).waitFor()
        return page.locator('.turn:visible').last()
      }
      const center = el => el.evaluate(node => node.scrollIntoView({ block: 'center', behavior: 'instant' }))
      const visibleSample = async el => {
        await el.waitFor()
        await page.waitForFunction(node => {
          const box = node.getBoundingClientRect()
          return node.contains(document.elementFromPoint(box.left + box.width / 2, box.top + box.height / 2))
        }, await el.elementHandle())
      }
      const drill = await send('值班查证 ' + operations.warning)
      const link = drill.getByRole('link', {name:/核对演练原件/})
      await link.waitFor()
      assert.match(await drill.innerText(), /仅关联/)
      await center(drill.getByTestId('frame-answer'))
      await shot('duty')
      await link.click()
      const source = page.getByLabel('所选演练原件')
      await source.waitFor()
      assert.equal(new URL(page.url()).searchParams.get('origin_warning'), operations.warning)
      assert.match(await page.locator('.step-body .tool').innerText(), /nasa_glc._normalize_rows/)
      await visibleSample(source)
      await shot('clean')
      await page.goBack()
      await link.waitFor()
      const draft = await send('值班查证 ' + operations.draft)
      assert.match(await draft.innerText(), /草稿未发布/)
      assert.equal(await draft.getByRole('link',{name:'查看处置'}).count(), 0)
      for (const [name, expected] of [['day','0.15 mm'], ['hour','0 mm'], ['grid','缺测']]) {
        const turn = await send(operations[name])
        const original = turn.getByRole('link', {name:/核对原始读数/})
        await original.waitFor()
        await center(turn.getByTestId('frame-answer'))
        await shot(name)
        await original.click()
        const receipt = page.getByLabel('所选降水原始读数')
        await receipt.waitFor()
        assert.ok((await receipt.locator('article').innerText()).includes(expected))
        const href = new URL(page.url())
        assert.equal(href.searchParams.get('step'), 'quality')
        assert.ok(href.searchParams.get('rain_pin') && href.searchParams.get('batch_version'))
        await visibleSample(receipt)
        await shot(name+'-receipt')
        if (name === 'day') {
          await page.locator('.step-rail a').last().click()
          await receipt.waitFor()
          assert.equal(new URL(page.url()).searchParams.get('rain_pin'), href.searchParams.get('rain_pin'))
          await page.goBack()
          await receipt.waitFor()
        }
        await page.goBack()
        await original.waitFor()
        if (name === 'hour') {
          await page.route('**/api/v1/datasets/precip-hourly/jobs/*', async route => {
            const response = await route.fetch()
            const job = await response.json()
            job.result.version += '-wrong'
            await route.fulfill({response, json:job})
          }, {times:1})
          await original.click()
          await page.getByText('原批次编号或版本与处理回执不一致，请返回来源核对。').first().waitFor()
          assert.equal(await receipt.count(),0)
          await page.goBack()
          await original.waitFor()
        }
      }
      const consumed = await send(operations.day + '，哪个智能体用过？')
      await consumed.locator('[data-action="chain.explain"]').waitFor()
      assert.match(await consumed.innerText(), /perceive\.real/)
      await center(consumed.getByTestId('frame-answer'))
      await shot('consumption')
      await vis('access-logout').click()
      await vis('access-login').waitFor()
      await page.goto('about:blank')
      assert.deepEqual(errors, [])
      console.log(width, 'S4.3 drill, draft, reads, returns, wrong version OK')
    } catch (err) {
      await shot("failure")
      throw err
    } finally {
      await page.close()
    }
  }
} finally {
  // Allow the preview's 1s keep-alive to drain before Chromium terminates on Windows.
  await new Promise(resolve => setTimeout(resolve, 1200))
  await browser.close()
}

/** Isolated S4.4 browser check. Temporary credentials arrive over stdin only. */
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
      const turn = await send(operations.question)
      const label = turn.getByTestId('priority-mode')
      await label.waitFor()
      assert.match(await label.innerText(), /模型选项/)
      assert.match(await turn.innerText(), /先看质量标记/)
      const link = turn.getByRole('link',{ name: /核对原始读数/ })
      await link.waitFor()
      await label.evaluate(el => el.scrollIntoView({ block: 'center', behavior: 'instant' }))
      await shot('selector-fixture')
      await link.click()
      const receipt = page.getByLabel('所选降水原始读数')
      await receipt.waitFor()
      assert.match(await receipt.innerText(), /0\.15 mm/)
      await page.goBack()
      await label.waitFor()
      const local = await send(operations.question.replace('09-01','09-02'))
      await local.getByTestId('priority-mode').waitFor()
      assert.match(await local.innerText(), /已回退到规则查证/)
      assert.match(await local.innerText(), /无降水/)
      await local.getByTestId('priority-mode').evaluate(el => el.scrollIntoView({ block: 'center', behavior: 'instant' }))
      await shot('selector-fallback')
      await vis('access-logout').click()
      await vis('access-login').waitFor()
      await page.goto('about:blank')
      assert.deepEqual(errors, [])
      console.log(width, 'S4.4 fixture choice + receipt + no-grant fallback OK')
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

/** Isolated S4.2 browser check. Temporary credentials arrive over stdin only. */
import { chromium } from '@playwright/test'
import assert from 'node:assert/strict'
import { readFileSync } from 'node:fs'
import { join } from 'node:path'

const { port, out, operator, key, question } = JSON.parse(readFileSync(0, 'utf8'))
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
      await vis('field-message').fill(question)
      await vis('send').click()
      const transfer = vis('project-read')
      await transfer.getByRole('combobox').selectOption('paper')
      await transfer.getByRole('button', { name: '切换并查询' }).click()
      const links = page.locator('[data-action="evidence.inspect"] a[href*="research_input"]')
      await links.nth(1).waitFor()
      assert.equal(await links.count(), 2)
      const answer = vis('frame-answer')
      assert.match(await answer.innerText(), /引用段落变化不能单独证明风险变化/)
      assert.match(await answer.innerText(), /3 项可比指标都相同/)
      await answer.evaluate(el => el.scrollIntoView({ block: 'center', behavior: 'instant' }))
      await shot('bomi')
      const ids = new Set()
      for (const [i, number] of [25, 14].entries()) {
        const link = links.nth(i)
        const url = await link.evaluate(el => el.href)
        ids.add(new URL(url).searchParams.get('research_run'))
        await link.click()
        const selected = page.locator('.evidence__selected[open]')
        await selected.waitFor()
        assert.ok((await selected.innerText()).includes('第 ' + number + ' 页'))
        if (!i) await shot('citation')
        await page.goBack()
        await link.waitFor()
        assert.equal(await link.evaluate(el => el.href), url)
      }
      assert.equal(ids.size, 2)
      await vis('read-return').click()
      await vis('continued-read').waitFor()
      assert.match(await vis('frame-answer').innerText(), /已在科研项目完成查询/)
      assert.doesNotMatch(await page.locator('.turn:visible').last().innerText(), /run_[a-f0-9]{16}/)
      await vis('access-logout').click()
      await vis('access-login').waitFor()
      await page.goto('about:blank')
      assert.deepEqual(errors, [])
      console.log(width, 'Bomi transfer, both citations and return OK')
    } finally {
      await page.close()
    }
  }
} finally {
  // Allow the preview's 1s keep-alive to drain before Chromium terminates on Windows.
  await new Promise(resolve => setTimeout(resolve, 1200))
  await browser.close()
}

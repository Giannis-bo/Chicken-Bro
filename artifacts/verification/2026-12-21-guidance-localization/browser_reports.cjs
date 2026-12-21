// Run on the cloud as the unprivileged browser user. The two cookies arrive only on stdin.
const fs = require('node:fs')
const assert = require('node:assert/strict')
const runtime = '/opt/chickenbro-candidates/poe2-20260918/runtime/browser'
const {chromium} = require(runtime + '/node_modules/playwright')
const data = JSON.parse(fs.readFileSync(0, 'utf8'))
const origin = 'https://www.chickenbro.cloud'
const root = origin + data.prefix
let stage = 'start'
async function check() {
  const results = []
  const browser = await chromium.launch({
    executablePath: runtime + '/chrome-headless-shell-linux64/chrome-headless-shell',
    headless: true,
    env: {...process.env, LD_LIBRARY_PATH: runtime + '/root/usr/lib/x86_64-linux-gnu',
      FONTCONFIG_FILE: runtime + '/fonts.conf'},
    args: ['--no-sandbox', '--disable-background-networking', '--host-resolver-rules=MAP www.chickenbro.cloud 127.0.0.1']
  })
  try {
    for (const [width, height] of [[1440, 1000], [390, 844], [844, 390]]) {
      stage = 'open-' + width
      const context = await browser.newContext({viewport: {width, height}, hasTouch: width < 1000, locale: 'zh-CN'})
      let writes = 0
      await context.route('**/*', async route => {
        const req = route.request()
        const url = new URL(req.url())
        if (url.origin !== origin) return route.abort()
        if (req.method() === 'POST' && /\/(jobs|builds|build-imports|snapshots)(?:\/|$)/u.test(url.pathname)) {
          writes++
          return route.abort()
        }
        await route.continue()
      })
      await context.addCookies([
        {name: data.cookie, value: data.token, url: origin, httpOnly: true, secure: true, sameSite: 'Lax'},
        {name: data.csrfCookie, value: data.csrf, url: origin, secure: true, sameSite: 'Lax'}
      ])
      const page = await context.newPage()
      const failures = []
      page.setDefaultTimeout(25000)
      page.on('pageerror', e => failures.push(e.name))
      page.on('response', r => {
        const u = new URL(r.url())
        if (u.origin === origin && r.status() >= 400 && !u.pathname.endsWith('/avatar')) {
          failures.push(u.pathname.split('/').filter(Boolean).slice(0, 3).join('/') + ' ' + r.status())
        }
      })
      const noOverflow = async () => {
        const diff = await page.evaluate(() => document.documentElement.scrollWidth - window.innerWidth)
        assert.ok(diff <= 1, 'viewport overflow')
      }
      stage = 'history-' + width
      await page.goto(root + '/simc', {waitUntil: 'domcontentloaded'})
      await page.locator('[data-runtime-status="available"]').getByText('游戏 12.1.7.71535').waitFor()
      await page.getByRole('button', {name:'模拟任务', exact:true}).click()
      for (const [index, job] of data.jobs.entries()) {
        stage = 'select-' + width + '-' + index
        assert.match(job.id, /^[a-f0-9-]{36}$/)
        await page.locator('button[data-job-id="' + job.id + '"]').click()
        stage = 'report-' + width + '-' + index
        await page.getByRole('heading', {name: '模拟报告', exact: true}).waitFor()
        await page.getByText('先祖：熔岩爆裂', {exact: true}).first().waitFor()
        await page.locator('summary').filter({hasText: '运行记录与来源'}).click()
        await page.getByText('国服名称已匹配', {exact: true}).waitFor()
        await page.getByText(job.catalog, {exact: true}).waitFor()
        const text = await page.locator('body').innerText()
        assert.ok(!/未匹配|待收录|ancestor:|primal_(?:fire|storm)_elemental/.test(text))
        const abilities = await page.locator('table').filter({hasText:'贡献量'}).locator('tbody tr td:first-child span').allTextContents()
        const buffs = await page.getByRole('heading', {name: '增益覆盖', exact:true})
          .locator('..').locator('div > div > div > span').allTextContents()
        assert.deepEqual(abilities, job.abilities)
        assert.deepEqual(buffs, job.buffs)
        await noOverflow()
        results.push({width, height, case:job.name, abilities:abilities.length, buffs:buffs.length})
        stage = 'back-' + width + '-' + index
        // The visible label has a CSS ::before arrow in the accessible name.
        await page.locator('article[data-job-status="succeeded"]')
          .getByRole('button', {name:/^(?:←\s*)?返回模拟任务$/u}).click()
        await page.locator('button[data-job-id="' + job.id + '"]').waitFor()
      }
      assert.equal(writes, 0)
      assert.deepEqual(failures, [])
      await context.close()
    }
    process.stdout.write(JSON.stringify(results))
  } finally {
    await browser.close()
  }
}

check().catch(error => {
  console.error('browser check failed', stage, error.name)
  process.exitCode = 1
})

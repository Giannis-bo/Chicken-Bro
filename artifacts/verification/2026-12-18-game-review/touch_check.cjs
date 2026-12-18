// Run on the cloud as the unprivileged browser user. The two cookies arrive only on stdin.
const fs = require('node:fs')
const assert = require('node:assert/strict')
const path = require('node:path')
const runtime = '/opt/chickenbro-candidates/poe2-20260918/runtime/browser'
const {chromium} = require(runtime + '/node_modules/playwright')
const data = JSON.parse(fs.readFileSync(0, 'utf8'))
const origin = 'https://www.chickenbro.cloud'
const root = origin + data.prefix
const screens = process.argv[2]
let stage = 'start'
async function check() {
  const results = []
  const browser = await chromium.launch({
    executablePath: runtime + '/chrome-headless-shell-linux64/chrome-headless-shell',
    headless: true,
    args: ['--no-sandbox', '--disable-background-networking', '--host-resolver-rules=MAP www.chickenbro.cloud 127.0.0.1']
  })
  try {
    for (const [width, height] of [[390, 844], [844, 390]]) {
      stage = 'open-' + width
      const context = await browser.newContext({viewport: {width, height}, hasTouch: width < 1000, locale: 'zh-CN'})
      await context.grantPermissions(['clipboard-read', 'clipboard-write'], {origin})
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
      const button = name => page.getByRole('button', {name, exact: true})
      const noOverflow = async () => {
        const diff = await page.evaluate(() => document.documentElement.scrollWidth - window.innerWidth)
        assert.ok(diff <= 1, 'viewport overflow')
      }
      await page.goto(root + '/', {waitUntil:'domcontentloaded'})
      await button('流放之路 2').click()
      await page.locator('[aria-label="POE2 构筑"]').click()
      await page.locator('aside button[aria-pressed]').filter({hasText:'复核 V6 1.0 三武器组'}).first().click()
      const panel = page.locator('[data-art-ready="true"][data-tree-nodes="' + data.counts['1_0'] + '"]')
      await panel.waitFor({timeout:90000})
      const weapon = panel.getByLabel('天赋武器组',{exact:true})
      const field = panel.getByLabel('搜索天赋节点',{exact:true})
      const hit = async locator => {
        const box = await locator.boundingBox()
        const p = {x:Math.floor(box.x+box.width/2),y:Math.floor(box.y+box.height/2)}
        assert.ok(p.y>=0 && p.y<height && await locator.evaluate((el,p)=>el.contains(document.elementFromPoint(p.x,p.y)),p))
        return p
      }
      stage='toolbar-'+width
      await weapon.evaluate(el=>el.scrollIntoView({block:'center'}))
      await page.waitForTimeout(330)
      await hit(weapon)
      await weapon.tap({timeout:5000})
      await weapon.selectOption('3')
      assert.equal(await weapon.inputValue(),'3')
      await noOverflow()
      stage='search-'+width
      const p = await hit(field)
      await page.touchscreen.tap(p.x,p.y)
      assert.ok(await field.evaluate(el=>el===document.activeElement))
      await field.fill('13828')
      await panel.locator('[aria-label="天赋节点列表"] button').filter({hasText:'13828'}).first().waitFor()
      const top = Math.max(0,Math.floor((await panel.boundingBox()).y))
      await page.screenshot({path:path.join(screens,'controls-'+width+'.png'),clip:{x:0,y:top,width,height:height-top}})
      const clear = panel.getByLabel('清空节点搜索')
      await hit(clear)
      await clear.tap()
      assert.equal(await field.inputValue(),'')
      stage='focus-'+width
      await button('定位已点').evaluate(el=>el.scrollIntoView({block:'center'}))
      await page.waitForTimeout(260)
      await hit(button('定位已点'))
      await button('定位已点').tap()
      await noOverflow()
      assert.equal(failures.length,0)
      console.log(width,'weapon, search, clear, focus taps verified')
      results.push({width,height,weapon:true,search:true,clear:true,focus:true})
      await context.close()
    }
  } finally {await browser.close()}
  fs.writeFileSync(path.join(screens,'touch.json'), JSON.stringify(results,null,2))
}
check().catch(e => {console.error(stage,e.name,e.stack?.split('\n').find(s=>s.includes('touch_check.cjs:'))?.trim());process.exitCode=1})

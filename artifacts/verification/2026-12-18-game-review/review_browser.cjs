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
    if (!data.prefix) {
      stage = 'public-login'
      const guest = await browser.newPage({viewport: {width: 1280, height: 940}})
      await guest.goto(origin + '/', {waitUntil: 'domcontentloaded'})
      await guest.locator('#qq-login').waitFor()
      await guest.locator('a[href="#qq-login"]').click()
      assert.equal(await guest.evaluate(() => document.activeElement.id), 'qq-login')
      assert.ok(!(await guest.locator('body').innerText()).includes('测试账号'))
      await guest.close()
      console.log('verified guest QQ login entry')
    }
    for (const [width, height] of [[1440, 1000], [390, 844], [844, 390]]) {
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
      if (width === 1440) {
        stage = 'simc-identity'
        await page.goto(root + '/simc', {waitUntil: 'domcontentloaded'})
        await page.locator('[data-runtime-status="available"]').getByText('游戏 12.1.7.71535').waitFor()
        await noOverflow()
        stage = 'faq'
        await page.locator('a[aria-label^="FAQ"]').click()
        await page.locator('summary').filter({hasText: '认识鸡哥'}).click()
        await page.getByRole('heading', {name: '怀旧服和专家模式也能问吗？'}).waitFor()
        const faq = await page.locator('main[aria-labelledby="web-faq-title"]').innerText()
        assert.ok(faq.includes('GPT-6.3 Astra') && faq.includes('1.0 构筑使用新版 PoB'))
      }
      await page.goto(root + '/', {waitUntil: 'domcontentloaded'})
      await button('魔兽世界').waitFor()
      for (const [label, expected] of [['魔兽世界', '从经典旧世到正式服，魔兽世界都可以问'],
          ['流放之路 2', '聊聊 POE2 正式版的技能、构筑和装备制作']]) {
        stage = 'game-' + label + '-' + width
        await button(label).click()
        if (!await page.getByText(expected, {exact: true}).waitFor({timeout: 2200}).then(() => true, () => false)) {
          const reset = page.getByText('+ 新对话', {exact: true}).filter({visible: true})
          if (await reset.count()) await reset.first().click()
        }
        await page.getByText(expected, {exact: true}).waitFor()
        assert.equal(await button(label).getAttribute('aria-pressed'), 'true')
        await noOverflow()
      }
      stage = 'workspace-' + width
      const nav = page.locator('[aria-label="POE2 构筑"]')
      await nav.click({timeout: 4000})
      stage = 'workspace-open-' + width
      await page.getByRole('heading', {name: '我的构筑', exact: true}).waitFor()
      for (const [tree, text, sets] of [['1_0', '复核 V6 1.0 三武器组', 3], ['0_5', '复核 V6 0.5 旧构筑', 2]]) {
        stage = 'select-' + tree + '-' + width
        const build = page.locator('aside button[aria-pressed]').filter({hasText: text}).first()
        await build.click()
        const panel = page.locator('[data-tree-nodes="' + data.counts[tree] + '"][data-art-ready="true"]')
        stage = 'art-' + tree + '-' + width
        await panel.waitFor({timeout: 90000})
        const canvas = panel.locator('canvas')
        const weapons = panel.getByLabel('天赋武器组', {exact: true})
        assert.equal(await weapons.locator('option').count(), sets + 1)
        assert.ok((await panel.innerText()).includes('树版本 ' + tree.replace('_', '.')))
        const box = await canvas.boundingBox()
        assert.ok(box && box.width > 190 && box.height > 140)
        const legend = await panel.locator('[aria-label="天赋树图例"]').boundingBox()
        const controls = await button('定位已点').boundingBox()
        assert.ok(legend && controls && legend.y + legend.height <= box.y + 1 && controls.y >= box.y + box.height - 1)
        assert.equal(await panel.locator('[aria-label="天赋节点列表"] button').count(), sets === 3 ? 1 : 0)
        stage = 'weapon-' + tree + '-' + width
        if (sets === 3) {
          await weapons.selectOption('3')
          const row = panel.locator('[aria-label="天赋节点列表"] button').first()
          await row.click()
          assert.ok((await panel.locator('[aria-label="节点详情"]').innerText()).includes('已分配 · 武器组 3'))
          await weapons.selectOption('0')
        }
        stage = 'zoom-' + tree + '-' + width
        await button('查看全树').click()
        const before = await canvas.evaluate(el => el.toDataURL())
        await button('放大天赋树').click()
        await page.waitForFunction(url => document.querySelector('[data-tree-nodes] canvas').toDataURL() !== url, before)
        await button('定位已点').click()
        await noOverflow()
        if (width !== 844) await panel.screenshot({path: path.join(screens, width + '-' + tree + '.png')})
        if (sets === 3) {
          stage = 'copy-and-compare-' + width
          const group = page.locator('[aria-label="已解析角色"]')
          const bid = await group.locator('code').textContent()
          if (width === 1440) {
            await group.getByRole('button', {name: '复制 ID'}).click()
            await group.getByText('已复制，可粘贴到鸡哥对话中').waitFor()
            assert.equal(await page.evaluate(() => navigator.clipboard.readText()), bid)
          }
          const read = async suffix => page.evaluate(async url => {
            const response = await fetch(url, {credentials:'same-origin'})
            if (!response.ok) throw Error('read failed')
            return response.json()
          }, root + '/api/v2/poe2/' + suffix)
          const jobs = async () => (await read('jobs?buildId=' + bid)).items
          await button('② 对比').click()
          const heading = page.getByRole('heading', {name:'方案对比',exact:true})
          await heading.waitFor({timeout:65000})
          const level = 85
          let job = (await jobs()).find(j => j.changes.level === level)
          if (!job) {
            assert.equal(width, 1440)
            stage = 'submit-level'
            await page.locator('details select').first().selectOption('level')
            await page.locator('details input[type="number"]').fill(String(level))
            const changed = page.waitForResponse(r => r.url().endsWith('/poe2/jobs') && r.request().method()==='POST')
            await button('计算方案').click()
            job = await (await changed).json()
          }
          stage = 'new-comparison-' + width
          const selected = job.id
          await heading.locator('..').getByText('候选：角色 85 级',{exact:true}).waitFor({timeout:90000})
          job = await read('jobs/' + selected)
          assert.ok(job.status==='succeeded' && job.buildId===bid && job.changes.level===level)
          const original = await read('builds/' + bid)
          assert.ok(job.result.inputSha256===original.inputSha256 && original.summary.level===90)
          await noOverflow()
          stage = 'export-changed-' + width
          await button('导出候选方案').click()
          const code = await page.getByLabel('导出的构筑',{exact:true}).inputValue()
          assert.ok(code && code===job.result.exportCode)
          const xml = require('node:zlib').inflateSync(Buffer.from(code,'base64url'))
          const digest = require('node:crypto').createHash('sha256').update(xml).digest('hex')
          assert.ok(digest===job.result.outputSha256)
          assert.ok(/<Build\b[^>]*\blevel="85"/.test(xml.toString()))
          await noOverflow()
          stage = 'read-changed-tree-' + width
          const treeRead = page.waitForResponse(r => r.url().endsWith('/builds/'+bid+'/tree?jobId='+selected),{timeout:90000})
          await button('查看候选天赋树').click()
          const candidate = await (await treeRead).json()
          assert.ok(candidate.jobId===selected && candidate.inputSha256===digest && candidate.treeVersion==='1_0')
          await panel.waitFor({timeout:90000})
          assert.equal(await weapons.locator('option').count(), 4)
          await noOverflow()
          await button('返回原始构筑').click()
          assert.equal(await page.getByLabel('导出的构筑',{exact:true}).count(),0)
          const title = '复核 V6 候选回读 85'
          if (width===1440 && !await page.locator('aside button').filter({hasText:title}).count()) {
            stage = 'reimport'
            await button('＋ 导入新构筑').click()
            await page.getByLabel(/构筑名称/).fill(title)
            await page.getByLabel('构筑分享码',{exact:true}).fill(code)
            const imported = page.waitForResponse(r => r.url().endsWith('/poe2/builds') && r.request().method()==='POST',{timeout:90000})
            await button('导入构筑').click()
            const roundtrip = await (await imported).json()
            assert.ok(roundtrip.inputSha256===digest && roundtrip.gameVersion==='1_0')
          }
          stage = 'validate-reimport-' + width
          await page.locator('aside button[aria-pressed]').filter({hasText:title}).first().click()
          await group.getByText('85 级',{exact:true}).waitFor()
          const saved = await read('builds/' + await group.locator('code').textContent())
          assert.ok(saved.inputSha256===digest && saved.summary.level===85 && saved.gameVersion==='1_0')
          assert.deepEqual(saved.summary.weaponSetPoints,[0,0,1])
          await panel.waitFor({timeout:90000})
          await noOverflow()
          console.log('confirmed level 90 -> 85, candidate export hash, exact job tree and reimport',width)
        }
        results.push({width, height, tree, sets, nodes: data.counts[tree], canvas: [box.width,box.height], roundTrip:sets===3})
      }
      stage = 'browser-errors-' + width
      if (failures.length) console.log(JSON.stringify(failures))
      assert.equal(failures.length, 0)
      console.log('verified', width, 'both games, atlases, node focus, zoom, layout')
      await context.close()
    }
  } finally {
    await browser.close()
  }
  fs.writeFileSync(path.join(screens, 'browser.json'), JSON.stringify(results, null, 2))
}
check().catch(e => {
  console.error('browser check failed', stage, e.name, (e.message || '').match(/strict mode violation|Target closed|Timeout|not visible|read failed|locator[^:]*: Error/)?.[0], e.stack?.split('\n').find(s => s.includes('review_browser.cjs:'))?.trim())
  process.exitCode = 1
})

const {chromium} = require('/opt/chickenbro-candidates/poe2-20260918/runtime/browser/node_modules/playwright')
const assert = require('node:assert/strict')
const path = require('node:path')
const fs = require('node:fs')
const zlib = require('node:zlib')
const readline = require('node:readline')
const cp = require('node:child_process')
const origin='https://p1.invalid'
const code=zlib.deflateSync(fs.readFileSync(process.env.POE2_LIVE_FIXTURE)).toString('base64url')
const build = process.argv[2]
async function check(browser, env, mobile) {
  const prefix = env==='candidate'?'/poe2-candidate':''
  const base=path.resolve('apps/mini-taro/dist/'+env+'-'+build)
  const backend=cp.spawn('python3',[path.join(__dirname,'history_api.py')],{stdio:['pipe','pipe','inherit']})
  const pending=new Map()
  let seq=0
  const output=readline.createInterface({input:backend.stdout})
  output.on('line',line=>{
    const {n,resp}=JSON.parse(line)
    pending.get(n)?.(resp)
    pending.delete(n)
  })
  function rpc(record){
    return new Promise(resolve=>{
      const n=++seq
      pending.set(n,resolve)
      backend.stdin.write(JSON.stringify({...record,n})+'\n')
    })
  }
  const context=await browser.newContext({viewport:mobile?{width:390,height:844}:{width:1360,height:940},isMobile:mobile,hasTouch:mobile,serviceWorkers:'block'})
  const csrf='isolated-testing-'+env
  await context.addCookies([{name:env==='candidate'?'__Host-chickenbro-poe2-candidate-csrf':'__Host-chickenbro-csrf',value:csrf,url:origin+'/',secure:true}])
  let healthy=false,posts=0,polls=0,firstId,firstKey,stage='startup',errors=[],loadedTree=false,calculations=0
  let restoring=false,releaseHistory
  const heldHistory=new Promise(r=>{releaseHistory=r})
  const page=await context.newPage()
  page.setDefaultTimeout(22000)
  page.on('pageerror',err=>errors.push(err.name))
  await page.route('**/*',async route=>{
    try{
      const req=route.request(),url=new URL(req.url())
      if(url.origin!==origin || !url.pathname.startsWith(prefix+'/'))return route.abort()
      const p=url.pathname.slice(prefix.length)
      const reply=json=>route.fulfill({status:200,json})
      if(p==='/api/v2/me')return reply({connected:true,displayName:'P1'})
      if(p==='/api/v2/health/readiness')return reply(healthy?{status:'ready',components:{}}:{status:'partial',components:{worker_chat:{status:'partial',code:'WORKER_EXECUTION_STALLED'},worker_poe2:{status:'partial',code:'WORKER_QUEUE_DELAYED'},worker_simc:{status:'ready'}}})
      if(p==='/api/v2/admin/access')return reply({isAdmin:false})
      if(p.startsWith('/api/v2/poe2/')){
        const body=req.method()==='POST'?req.postDataJSON():undefined
        if(p==='/api/v2/poe2/jobs' && body) calculations++
        if(body)assert.ok(req.headers()['x-csrf-token']===csrf,'CSRF not bound')
        if(restoring&&p==='/api/v2/poe2/builds'&&req.method()==='GET')await heldHistory
        const resp=await rpc({method:req.method(),path:p+url.search,body})
        if(p==='/api/v2/poe2/build-imports'){
          assert.equal(resp.status,202)
          assert.equal(body.source,code)
          posts++
          if(posts===1){firstId=resp.json.id;firstKey=body.idempotencyKey;assert(firstKey);return route.abort('failed')}
          assert.equal(body.idempotencyKey,firstKey)
          assert.equal(resp.json.id,firstId)
        } else if(p.startsWith('/api/v2/poe2/build-imports/')){
          assert.equal(resp.json.id,firstId);polls++
        } else if(p.endsWith('/tree')){loadedTree=resp.status===200}
        return route.fulfill(resp)
      }
      if(p.startsWith('/api/'))return reply({items:[],avatarDataUrl:null})
      const file=path.resolve(base, p==='/'||p==='/poe2'?'index.html':'.'+p)
      if(file.startsWith(base+'/') && fs.existsSync(file) && fs.statSync(file).isFile())return route.fulfill({path:file})
      return route.fulfill({status:404,body:''})
    }catch(e){errors.push('route-'+e.name);await route.abort().catch(()=>{})}
  })
  try {
    stage='load'
    await page.goto(origin+prefix+'/poe2?game=poe2',{waitUntil:'domcontentloaded'})
    stage='lane tooltip'
    const health=page.locator('[data-health="partial"]')
    if(mobile)await health.tap();else await health.hover()
    const detail=health.locator('span')
    await detail.waitFor({state:'visible',timeout:3500})
    assert((await detail.textContent()).includes('对话执行超时、POE2 构筑导入与计算排队过久'))
    const box=await detail.boundingBox()
    assert(box.x>=0 && box.x+box.width<=page.viewportSize().width+1)
    await page.screenshot({path:process.env.P1+'/evidence/history-'+env+'-health.png'})
    stage='recovery'
    healthy=true
    await page.evaluate(()=>document.dispatchEvent(new Event('visibilitychange')))
    await page.locator('[data-health="ready"]').waitFor()
    stage='share code'
    const input=page.getByLabel('构筑分享码',{exact:true})
    await input.fill(code)
    const send=page.getByRole('button',{name:'导入构筑',exact:true})
    stage='lost response'
    await send.click()
    await page.locator('[role="alert"]:visible').first().waitFor()
    stage='replay'
    await send.click()
    await page.getByText('构筑排队中…',{exact:true}).waitFor()
    if(mobile){
      stage='reload-while-pending'
      restoring=true
      await page.reload({waitUntil:'domcontentloaded'})
      const checking=page.getByRole('button',{name:'正在检查导入记录…',exact:true})
      await checking.waitFor({timeout:4500})
      await input.fill(code)
      assert(await checking.isDisabled())
      assert.equal(await send.count(),0)
      restoring=false
      releaseHistory()
    }
    stage='computing'
    await page.getByText('正在解析构筑…',{exact:true}).waitFor()
    stage='saved build'
    await page.locator('[aria-label="已解析角色"]').waitFor()
    await page.locator('[aria-label="构筑详情"]').waitFor()
    assert.equal(await input.count() ? await input.inputValue() : '', '')
    await page.screenshot({path:process.env.P1+'/evidence/history-'+env+'-saved.png'})
    stage='tree'
    for(let j=0;j<70 && !loadedTree;j++)await page.waitForTimeout(250)
    assert(loadedTree)
    stage='history-page'
    assert((await rpc({seed:true})).ok)
    await page.reload({waitUntil:'domcontentloaded'})
    await page.locator('[aria-label="构筑详情"]').waitFor()
    await page.getByRole('button',{name:'② 对比',exact:true}).click()
    await page.getByRole('button',{name:'加载更早的方案'}).click()
    const picker=page.locator('[aria-label="历史候选方案"]')
    await page.waitForFunction(()=>document.querySelector('[aria-label="历史候选方案"]')?.options.length === 51)
    await picker.selectOption({index:50})
    const selection=await picker.boundingBox()
    assert(selection.x>=0 && selection.x+selection.width<=page.viewportSize().width+1)
    await page.screenshot({path:process.env.P1+'/evidence/history-'+env+'-page.png'})
    assert.equal(posts,2);assert(polls>=1);assert.equal(calculations,0)
    assert.deepEqual(errors,[])
    assert((await rpc({stop:true})).ok)
    console.log(JSON.stringify({env,mobile,posts,polls,tree:loadedTree,reloaded:mobile,verifiedBuilds:1,verifiedBaselines:1,archivedFailedCandidates:51,calculations,healthRecovery:true,errors}))
  } catch(e){
    console.error(JSON.stringify({env,stage,posts,polls,errors,issue:e.name,health:await page.locator('[data-health]').first().getAttribute('data-health',{timeout:500}).catch(()=>null),alert:await page.locator('[role="alert"]:visible').first().textContent({timeout:500}).then(s=>s.slice(0,80)).catch(()=>null)}))
    process.exitCode=1
  }finally{releaseHistory();backend.stdin.end();await context.close()}
}
async function main(){
  const runtime='/opt/chickenbro-candidates/poe2-20260918/runtime/browser'
  const browser=await chromium.launch({executablePath:runtime+'/chrome-headless-shell-linux64/chrome-headless-shell',headless:true,env:{...process.env,LD_LIBRARY_PATH:runtime+'/root/usr/lib/x86_64-linux-gnu',FONTCONFIG_FILE:runtime+'/fonts.conf'},args:['--no-sandbox','--disable-background-networking','--host-resolver-rules=MAP * ~NOTFOUND']})
  try{await check(browser,'production',false);await check(browser,'candidate',true)}
  finally{await browser.close()}
}
main().catch(e=>{console.error(e.name, String(e.message).split('\n')[0].slice(0,130));process.exitCode=1})

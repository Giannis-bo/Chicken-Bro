// @vitest-environment jsdom
import {act, createElement} from 'react'
import {createRoot, type Root} from 'react-dom/client'
import {beforeEach, afterEach, expect, it, vi} from 'vitest'
const api = vi.hoisted(() => ({deleteBuild: vi.fn(), getTree: vi.fn(), listBuilds: vi.fn(), listJobs: vi.fn(), importBuild: vi.fn(), getBuildImport: vi.fn(), calculate: vi.fn(), getJob: vi.fn(), getImport: vi.fn(), compare: vi.fn(), exportBuild: vi.fn(), craftingLink: vi.fn()}))
vi.mock('@wow-mini/api-client', () => ({wowApi: {poe2: api}}))
import WebPoe2 from './WebPoe2'
const build = {id: 'build-a', title: '测试 BD', gameVersion: '0.5', league: '', summary: {level: 96, className: 'Mercenary', ascendancy: 'Gemling Legionnaire'}, inputSha256: 'a'.repeat(64), engineVersion: 'v0.23.1', createdAt: '2026-09-18T00:00:00Z'}
const code = 'eNrtWEtv2zgQ_iseL1-testString1234=='
const success = (payload: unknown) => ({payload, fromFallback: false, error: ''})
const imported = {id: 'request-a', status: 'succeeded', build, errorCode: null}
const queued = {...imported, status: 'queued', build: null}
const baselineResult = {stats: {Life: 1234, Str: 231}, unsupported: [], skills: [{index: 1, gems: [{name: 'Shield Wall', level: 20}]}], skillSetup: [{index: 1, source: 'configured', slot: '', gems: [{name: 'Shield Wall', level: 20, kind: 'skill'}, {name: 'Bleed III', level: 1, kind: 'support'}]}], allocatedNodes: [1], effectiveConfig: {enemyIsBoss: 'Pinnacle'}, engineVersion: build.engineVersion, inputSha256: build.inputSha256, exportCode: 'test-code'}
const savedBaseline = {id: 'baseline', buildId: build.id, status: 'succeeded', changes: {}, result: baselineResult}
let container: HTMLDivElement, root: Root
beforeEach(() => {
  vi.stubGlobal('IS_REACT_ACT_ENVIRONMENT', true)
  vi.resetAllMocks()
  sessionStorage.clear()
  api.listBuilds.mockResolvedValue(success({items: []}))
  api.getTree.mockResolvedValue({fromFallback: true, problemCode: 'POE2_TREE_UNAVAILABLE'})
  api.listJobs.mockResolvedValue(success({nextCursor: null, baselineJobId: savedBaseline.id, items: [savedBaseline]}))
  api.importBuild.mockResolvedValue(success(imported))
  container = document.createElement('div'); document.body.append(container); root = createRoot(container)
})
afterEach(async () => {await act(async () => root.unmount()); container.remove(); vi.unstubAllGlobals()})
const button = (text: string) => Array.from(container.querySelectorAll('button')).find(b => b.textContent === text)!
const render = (csrfToken = 'csrf') => act(async () => root.render(createElement(WebPoe2, {auth: {kind: 'web', csrfToken}})))
const enter = (text: string) => act(async () => {
  const el = container.querySelector<HTMLTextAreaElement>('[aria-label="构筑分享码"]')!
  Object.getOwnPropertyDescriptor(HTMLTextAreaElement.prototype, 'value')!.set!.call(el, text)
  el.dispatchEvent(new Event('input', {bubbles: true}))
})
const click = (text: string) => act(async () => button(text).click())
it('imports once and immediately shows character, attributes and skills in a two-step flow', async () => {
  sessionStorage.setItem('poe2-import:01', 'old-import')
  await render()
  expect(container.textContent).toContain('IMPORT CODE FOR PATH OF BUILDING')
  expect(container.querySelector('a[href="https://github.com/PathOfBuildingCommunity/PathOfBuilding-PoE2/releases"]')).not.toBeNull()
  expect(container.querySelector('input[type="file"]')).toBeNull()
  expect(container.querySelector('[aria-label="角色链接"]')).toBeNull()
  expect(container.textContent).not.toContain('使用示例构筑')
  expect(api.getImport).not.toHaveBeenCalled()
  await enter(`  ${code}\n`); await click('导入构筑')
  expect(api.importBuild).toHaveBeenCalledWith({source: code, title: '我的 POE2 构筑', league: '', idempotencyKey: expect.any(String)}, expect.anything())
  const card = container.querySelector('[aria-label="已解析角色"]')!
  expect(card.textContent).toContain('96 级'); expect(card.textContent).toContain('佣兵'); expect(card.textContent).toContain('古灵使徒斗士')
  expect(card.textContent).not.toContain('已保存为构筑'); expect(card.textContent).not.toContain('信息来自本次'); expect(card.textContent).not.toContain('继续对比')
  expect(button('① 导入').getAttribute('aria-current')).toBe('step')
  expect(container.querySelectorAll('nav[aria-label="构筑操作步骤"] button')).toHaveLength(2)
  expect(container.querySelector('[aria-label="构筑详情"]')?.textContent).toContain('1,234')
  expect(container.querySelector('[aria-label="构筑详情"]')?.textContent).toContain('盾墙')
  expect(container.querySelector('[aria-label="技能搭配"] article h4')?.textContent).toContain('盾墙')
  expect(container.querySelector('[aria-label="技能搭配"] article ul')?.textContent).toContain('流血 III')
  expect(container.querySelector('[aria-label="构筑详情"]')?.textContent).not.toContain('巅峰首领')
  expect(api.getTree).toHaveBeenCalledWith(build.id, expect.anything(), undefined)
  expect(api.calculate).not.toHaveBeenCalled()
  await click('② 对比')
  expect(button('② 对比').getAttribute('aria-current')).toBe('step')
})
it.each(['', '  ', 'https://poe.ninja/poe2/builds/char', '<PathOfBuilding2/>', '明显不是导入码', 'invalid code!'])('rejects a non-code input before calling the API: %s', async input => {
  await render(); await enter(input); await click('导入构筑')
  expect(container.querySelector('[role="alert"]')?.textContent).toContain('这里只接受 PoB 2 字符串')
  expect(api.importBuild).not.toHaveBeenCalled()
})
it('shows server rejection for a syntactically plausible but invalid code', async () => {
  api.importBuild.mockResolvedValue({fromFallback: true, problemCode: 'POE2_BUILD_FORMAT_INVALID'})
  await render(); await enter(code); await click('导入构筑')
  expect(container.querySelector('[role="alert"]')?.textContent).toContain('这里只接受 PoB 2 字符串')
  expect(container.querySelector('[aria-label="已解析角色"]')).toBeNull()
})
it('follows a queued import to completion without posting the share code again', async () => {
  vi.useFakeTimers()
  try {
    api.importBuild.mockResolvedValueOnce(success(queued))
    api.getBuildImport.mockResolvedValueOnce(success({...queued, status: 'running'})).mockResolvedValueOnce(success(imported))
    await render(); await enter(code); await click('导入构筑')
    expect(container.textContent).toContain('排队中')
    await act(async () => vi.advanceTimersByTimeAsync(2000))
    expect(api.getBuildImport).toHaveBeenCalledWith(queued.id, expect.anything())
    expect(container.textContent).toContain('正在解析')
    await act(async () => vi.advanceTimersByTimeAsync(4000))
    expect(api.importBuild).toHaveBeenCalledTimes(1)
    expect(container.querySelector('[aria-label="已解析角色"]')).not.toBeNull()
  } finally {vi.useRealTimers()}
})
it('resumes the latest pending import on reload and retries a failed status read without another POST', async () => {
  vi.useFakeTimers()
  try {
    api.listBuilds.mockResolvedValueOnce(success({items: [{...build, id: 'old'}], pendingImport: queued}))
    api.getBuildImport.mockRejectedValueOnce(new Error('timeout')).mockResolvedValueOnce(success(imported))
    await render()
    expect(container.textContent).toContain('排队中')
    await act(async () => vi.advanceTimersByTimeAsync(2000))
    await click('继续查看导入进度')
    await act(async () => vi.advanceTimersByTimeAsync(2000))
    expect(api.getBuildImport).toHaveBeenCalledTimes(2)
    expect(api.getBuildImport).toHaveBeenLastCalledWith(queued.id, expect.anything())
    expect(api.importBuild).not.toHaveBeenCalled()
    expect(container.querySelector('[aria-label="已解析角色"]')).not.toBeNull()
  } finally {vi.useRealTimers()}
})
it('lets a returning user browse old builds while an import finishes without changing the selected build or step', async () => {
  vi.useFakeTimers()
  try {
    api.listBuilds.mockResolvedValueOnce(success({items: [{...build, id:'old', title:'旧构筑'}], pendingImport:queued}))
    api.getBuildImport.mockResolvedValueOnce(success(imported))
    await render()
    const previous = container.querySelector<HTMLButtonElement>('aside button[aria-pressed]')!
    expect(previous.disabled).toBe(false)
    await act(async () => previous.click())
    expect(container.textContent).toContain('排队中')
    await click('② 对比')
    await act(async () => vi.advanceTimersByTimeAsync(2000))
    expect(previous.getAttribute('aria-pressed')).toBe('true')
    expect(button('② 对比').getAttribute('aria-current')).toBe('step')
    expect(container.textContent).toContain(build.title)
    expect(api.listJobs).not.toHaveBeenCalledWith(build.id, expect.anything())
    expect(api.importBuild).not.toHaveBeenCalled()
    expect(api.calculate).not.toHaveBeenCalled()
  } finally {vi.useRealTimers()}
})
it('does not replace the build selected during a delayed import POST', async () => {
  let finish!: (v:unknown) => void
  api.listBuilds.mockResolvedValueOnce(success({items:[{...build,id:'old',title:'已有构筑'}]}))
  api.importBuild.mockImplementationOnce(() => new Promise(resolve => {finish=resolve}))
  await render(); await click('＋ 导入新构筑'); await enter(code); await click('导入构筑')
  const old = container.querySelector<HTMLButtonElement>('aside button[aria-pressed]')!
  await act(async () => old.click())
  await act(async () => finish(success(imported)))
  expect(old.getAttribute('aria-pressed')).toBe('true')
  expect(api.importBuild).toHaveBeenCalledTimes(1)
  expect(api.listJobs).not.toHaveBeenCalledWith(build.id, expect.anything())
})
it('stops import polling on logout and does not read a job using the next account', async () => {
  vi.useFakeTimers()
  try {
    api.importBuild.mockResolvedValueOnce(success(queued))
    await render('A'); await enter(code); await click('导入构筑')
    await render('B')
    await act(async () => vi.advanceTimersByTimeAsync(6000))
    expect(api.getBuildImport).not.toHaveBeenCalled()
    expect(container.querySelector('[aria-label="已解析角色"]')).toBeNull()
  } finally {vi.useRealTimers()}
})
it('allows a new attempt after terminal import failure', async () => {
  api.importBuild.mockResolvedValueOnce(success({...queued, status: 'failed', errorCode: 'POE2_ENGINE_BUSY'}))
  await render(); await enter(code); await click('导入构筑')
  expect(container.querySelector('[role="alert"]')?.textContent).toContain('计算资源正在使用')
  await click('导入构筑')
  expect(api.importBuild.mock.calls[0]![0].idempotencyKey).not.toBe(api.importBuild.mock.calls[1]![0].idempotencyKey)
  expect(container.querySelector('[aria-label="已解析角色"]')).not.toBeNull()
})
it('reuses the original key after a lost response or pending import and starts a new copy explicitly', async () => {
  api.importBuild.mockRejectedValueOnce(new Error('network timeout'))
    .mockResolvedValueOnce({fromFallback: true, problemCode: 'POE2_IMPORT_PENDING'})
  await render(); await enter(code); await click('导入构筑')
  const first = api.importBuild.mock.calls[0]![0].idempotencyKey
  expect(first).toBeTruthy()
  await click('导入构筑')
  expect(container.querySelector('[role="alert"]')?.textContent).toContain('正在导入')
  await click('导入构筑')
  expect(api.importBuild.mock.calls.map(([body]) => body.idempotencyKey)).toEqual([first, first, first])
  await click('＋ 导入新构筑'); await enter(code); await click('导入构筑')
  expect(api.importBuild.mock.calls[3]![0].idempotencyKey).not.toBe(first)
})
it('clears the success card for a new import while keeping saved history accessible', async () => {
  await render(); await enter(code); await click('导入构筑'); await click('＋ 导入新构筑')
  expect(container.querySelector('[aria-label="已解析角色"]')).toBeNull()
  expect(container.querySelector<HTMLTextAreaElement>('[aria-label="构筑分享码"]')?.value).toBe('')
  expect(button('② 对比').disabled).toBe(true)
  const history = container.querySelector<HTMLButtonElement>('aside button[aria-pressed]')!
  expect(history.textContent).toContain(build.title)
  await act(async () => history.click())
  expect(button('① 导入').getAttribute('aria-current')).toBe('step')
})
it('waits for pending history on reload before accepting another default import', async () => {
  vi.useFakeTimers()
  try {
    let finish!: (value: unknown) => void
    api.listBuilds.mockImplementationOnce(() => new Promise(resolve => {finish = resolve}))
    api.getBuildImport.mockResolvedValueOnce(success(imported))
    await render(); await enter(code)
    expect(button('正在检查导入记录…').disabled).toBe(true)
    await act(async () => button('正在检查导入记录…').click())
    await act(async () => finish(success({items: [], pendingImport: queued})))
    await act(async () => vi.advanceTimersByTimeAsync(2000))
    expect(api.importBuild).not.toHaveBeenCalled()
    expect(api.getBuildImport).toHaveBeenCalledWith(queued.id, expect.anything())
    expect(container.querySelector('[aria-label="已解析角色"]')).not.toBeNull()
  } finally {vi.useRealTimers()}
})
it('merges late history without replacing an explicitly requested new copy or moving the current step', async () => {
  let finish!: (value: unknown) => void
  api.listBuilds.mockImplementationOnce(() => new Promise(resolve => {finish = resolve}))
  await render(); await click('＋ 导入新构筑'); await enter(code); await click('导入构筑')
  await act(async () => finish(success({items: [{...build, id: 'old', title: '旧构筑'}], pendingImport: queued})))
  expect(api.getBuildImport).not.toHaveBeenCalled()
  expect(container.querySelector('aside button[aria-pressed="true"]')?.textContent).toContain(build.title)
  expect(container.querySelector('[aria-label="已解析角色"]')?.textContent).toContain('96 级')
  expect(container.textContent).toContain('旧构筑')
  expect(button('① 导入').getAttribute('aria-current')).toBe('step')
  expect(api.listJobs).not.toHaveBeenCalledWith('old', expect.anything())
})
it('ignores an old account import response after account change', async () => {
  let finish!: (value: unknown) => void
  api.importBuild.mockImplementationOnce(() => new Promise(resolve => {finish = resolve}))
  await render('A'); await enter(code); await click('导入构筑')
  await render('B'); await act(async () => finish(success(imported)))
  expect(container.querySelector('[aria-label="已解析角色"]')).toBeNull()
  expect(container.textContent).not.toContain(build.title)
  expect(container.querySelector<HTMLTextAreaElement>('[aria-label="构筑分享码"]')?.value).toBe('')
})
it('keeps comparison focused and retains character and tree on the import step', async () => {
  api.listBuilds.mockResolvedValue(success({items: [build]}))
  const result = {stats: {Life: 100, CombinedDPS: 10}, unsupported: [], skills: [], allocatedNodes: [], effectiveConfig: {}, engineVersion: build.engineVersion, inputSha256: build.inputSha256, exportCode: 'test-code'}
  api.listJobs.mockResolvedValue(success({nextCursor: null, baselineJobId: savedBaseline.id, items: [
    {id: 'candidate', buildId: build.id, status: 'succeeded', changes: {level: 91}, result},
    {id: 'baseline', buildId: build.id, status: 'succeeded', changes: {}, result},
  ]}))
  api.compare.mockResolvedValue(success({baselineChanges: {}, candidateChanges: {level: 91}, metrics: {Life: {baseline: 100, candidate: 110, delta: 10, percent: 10}}}))
  await render()
  expect(api.compare).toHaveBeenCalledWith(['baseline', 'candidate'], expect.anything())
  await click('② 对比')
  expect(container.textContent).toContain('方案对比')
  expect(container.querySelector('[aria-label="查看方案"]')).toBeNull()
  expect(container.querySelector('[aria-label="构筑详情"]')).toBeNull()
  expect(container.querySelector('[aria-label="构筑天赋树"]')).toBeNull()
  expect(container.textContent).not.toContain('计算记录与状态')
  expect(button('计算方案')).toBeDefined()
  await click('① 导入')
  expect(container.querySelector('[aria-label="构筑详情"]')).not.toBeNull()
  expect(container.querySelector('[aria-label="构筑天赋树"]')).not.toBeNull()
  expect(container.textContent).toContain('技能搭配')
})
it('skips quarantined jobs and mismatched results when selecting a comparison or export', async () => {
  const valid = {...savedBaseline, id: 'valid', changes: {level: 91}, result: {...baselineResult, exportCode: 'valid-only'}}
  api.listBuilds.mockResolvedValue(success({items: [build]}))
  api.listJobs.mockResolvedValue(success({nextCursor: null, baselineJobId: savedBaseline.id, items: [
    {...valid, id: 'rejected', status: 'failed', errorCode: 'POE2_RESULT_BASELINE_MISMATCH', result: null},
    {...valid, id: 'foreign', result: {...baselineResult, inputSha256: 'b'.repeat(64)}},
    {...savedBaseline, id: 'different-engine', result: {...baselineResult, engineVersion: 'v0.26.0'}},
    valid, savedBaseline,
  ]}))
  api.compare.mockResolvedValue(success({baselineChanges: {}, candidateChanges: valid.changes, metrics: {}}))
  await render()
  expect(api.compare).toHaveBeenCalledWith(['baseline', 'valid'], expect.anything())
  expect(container.textContent).toContain('已跳过 3 条与当前构筑不匹配的计算记录')
  await click('② 对比')
  await click('导出候选方案')
  expect(container.querySelector<HTMLTextAreaElement>('[aria-label="导出的构筑"]')?.value).toBe('valid-only')
})
it('exports the successful candidate and requests its tree only on demand', async () => {
  const changed = {id: 'changed', buildId: build.id, status: 'succeeded', changes: {level: 91},
    result: {...baselineResult, exportCode: 'changed-only', unsupported: ['Your unreserved Spirit is negative']}}
  api.listBuilds.mockResolvedValue(success({items: [build]}))
  api.listJobs.mockResolvedValue(success({nextCursor: null, baselineJobId: savedBaseline.id, items: [changed, {...savedBaseline, result: {
    ...baselineResult, unsupported: ['Passive points exceed level budget (all quest rewards assumed)']}}]}))
  api.compare.mockResolvedValue(success({baselineChanges: {}, candidateChanges: changed.changes, metrics: {}}))
  api.exportBuild.mockResolvedValue(success({exportCode: 'baseline-only'}))
  await render()
  await click('② 对比')
  expect(container.textContent).toContain('可用精魂为负')
  expect(container.textContent).toContain('天赋点超过当前等级预算')
  expect(api.getTree).toHaveBeenCalledTimes(1)
  await click('导出候选方案')
  const exported = () => container.querySelector<HTMLTextAreaElement>('[aria-label="导出的构筑"]')?.value
  expect(exported()).toBe('changed-only')
  expect(api.exportBuild).not.toHaveBeenCalled()
  await click('查看候选天赋树')
  expect(api.getTree).toHaveBeenLastCalledWith(build.id, expect.anything(), changed.id)
  await click('返回原始构筑')
  expect(exported()).toBeUndefined()
  await click('导出原始构筑')
  expect(exported()).toBe('baseline-only')
  await click('② 对比')
  expect(exported()).toBeUndefined()
})
it('recovers individual job reads without recalculating or discarding other completed jobs', async () => {
  vi.useFakeTimers()
  try {
    const queued = {id: 'queued', buildId: build.id, status: 'queued', changes: {level: 90}, result: null}
    api.listBuilds.mockResolvedValue(success({items: [build]}))
    api.listJobs.mockResolvedValue(success({nextCursor: null, baselineJobId: null, items: [queued, {...savedBaseline, status: 'running', result: null}]}))
    api.getJob.mockRejectedValueOnce(new Error('network')).mockResolvedValueOnce(success(savedBaseline))
      .mockResolvedValueOnce(success({...queued, status: 'succeeded', result: baselineResult}))
    api.compare.mockResolvedValue(success({baselineChanges: {}, candidateChanges: queued.changes, metrics: {}}))
    await render(); await click('② 对比')
    await act(async () => {await vi.advanceTimersByTimeAsync(2000)})
    expect(container.textContent).toContain('原始构筑：已完成')
    await act(async () => {await vi.advanceTimersByTimeAsync(4000)})
    expect(button('计算方案').disabled).toBe(false)
    expect(container.textContent).toContain('方案对比')
    expect(api.getJob).toHaveBeenCalledTimes(3)
    expect(api.calculate).not.toHaveBeenCalled()
  } finally {vi.useRealTimers()}
})
it('bounds repeated polling failures and lets the player resume the existing task', async () => {
  vi.useFakeTimers()
  try {
    api.listBuilds.mockResolvedValue(success({items: [build]}))
    api.listJobs.mockResolvedValue(success({nextCursor: null, baselineJobId: null, items: [{...savedBaseline, status: 'queued', result: null}]}))
    api.getJob.mockResolvedValue({fromFallback: true, problemCode: 'NETWORK'})
    await render()
    for (const delay of [2000, 4000, 8000, 60000]) await act(async () => {await vi.advanceTimersByTimeAsync(delay)})
    expect(api.getJob).toHaveBeenCalledTimes(3)
    api.getJob.mockResolvedValue(success(savedBaseline))
    await click('继续查询')
    await act(async () => {await vi.advanceTimersByTimeAsync(2000)})
    expect(container.querySelector('[aria-label="构筑详情"]')).not.toBeNull()
    expect(api.calculate).not.toHaveBeenCalled()
  } finally {vi.useRealTimers()}
})
it('retries only the read on a lost history response', async () => {
  api.listBuilds.mockResolvedValue(success({items: [build]}))
  api.listJobs.mockResolvedValueOnce({fromFallback: true, problemCode: 'NETWORK'})
  await render()
  expect(button('重新计算原始构筑')).toBeUndefined()
  await click('重试读取构筑详情')
  expect(container.querySelector('[aria-label="构筑详情"]')).not.toBeNull()
  expect(api.calculate).not.toHaveBeenCalled()
})
it('never enqueues on read and offers an explicit action for missing legacy results', async () => {
  api.listBuilds.mockResolvedValue(success({items: [build]}))
  api.listJobs.mockResolvedValue(success({nextCursor: null, baselineJobId: null, items: []}))
  api.calculate.mockResolvedValue(success({id: 'job-a', buildId: build.id, status: 'failed', changes: {}, errorCode: 'POE2_ENGINE_UNAVAILABLE', result: null}))
  await render()
  expect(api.calculate).not.toHaveBeenCalled()
  await click('② 对比'); await click('重新计算原始构筑')
  expect(api.calculate).toHaveBeenCalledWith({buildId: build.id, changes: {}, idempotencyKey: expect.any(String)}, expect.anything())
  expect(container.textContent).toContain('POE2_ENGINE_UNAVAILABLE')
  expect(container.textContent).not.toContain('计算成功')
})
it('restores an off-page baseline and browses 51 candidates without a job on account changes', async () => {
  const candidates = Array.from({length: 51}, (_, index) => ({...savedBaseline, id: 'job-' + index, changes: {level: 50 + index}}))
  api.listBuilds.mockResolvedValueOnce(success({items: [build]})).mockResolvedValueOnce(success({items: []}))
  api.listJobs.mockResolvedValueOnce(success({items: candidates.slice(0, 50), baseline: savedBaseline,
    baselineJobId: savedBaseline.id, nextCursor: 'job-49'}))
    .mockResolvedValueOnce(success({items: [candidates[50], savedBaseline], nextCursor: null}))
  api.compare.mockResolvedValue(success({baselineChanges: {}, candidateChanges: {}, metrics: {}}))
  await render()
  expect(container.textContent).toContain('231')
  await click('② 对比'); await click('加载更早的方案')
  expect(api.listJobs).toHaveBeenCalledWith(build.id, expect.anything(), 'job-49')
  const select = container.querySelector<HTMLSelectElement>('[aria-label="历史候选方案"]')!
  expect(select.options).toHaveLength(51)
  await act(async () => {select.value = 'job-50'; select.dispatchEvent(new Event('change', {bubbles: true}))})
  expect(api.compare).toHaveBeenLastCalledWith(['baseline', 'job-50'], expect.anything())
  await render('other')
  expect(container.textContent).not.toContain('231')
  expect(api.calculate).not.toHaveBeenCalled()
})
it('maps verified Chinese gems to original engine names and blocks an unverified Chinese input', async () => {
  api.listBuilds.mockResolvedValue(success({items: [build]}))
  api.listJobs.mockResolvedValue(success({nextCursor: null, baselineJobId: savedBaseline.id, items: [{id: 'baseline', buildId: build.id, status: 'succeeded', changes: {}, result: {...baselineResult, stats: {}, unsupported: [], skills: [], allocatedNodes: [], effectiveConfig: {}}}]}))
  api.calculate.mockResolvedValue(success({id: 'candidate', buildId: build.id, status: 'failed', changes: {}, result: null}))
  await render(); await click('② 对比')
  const select = container.querySelector<HTMLSelectElement>('select')!
  await act(async () => {select.value = 'gems'; select.dispatchEvent(new Event('change', {bubbles: true}))})
  const textarea = container.querySelector<HTMLTextAreaElement>('textarea')!
  const input = async (text: string) => act(async () => {Object.getOwnPropertyDescriptor(HTMLTextAreaElement.prototype, 'value')!.set!.call(textarea, text); textarea.dispatchEvent(new Event('input', {bubbles: true}))})
  await input('未知技能 III | 20 | 0'); await click('计算方案')
  expect(api.calculate).not.toHaveBeenCalled()
  expect(container.querySelector('[role="alert"]')?.textContent).toContain('国服名称待核实')
  await input('盾墙 | 20 | 0'); await click('计算方案')
  expect(api.calculate).toHaveBeenCalledWith(expect.objectContaining({changes: {skillGroups: [{index: 1, gems: [{name: 'Shield Wall', level: 20, quality: 0}]}]}}), expect.anything())
})
it('shows a recoverable error when build history cannot be read', async () => {
  api.listBuilds.mockResolvedValueOnce({payload: {items: []}, fromFallback: true, problemCode: 'AUTH_REQUIRED'})
  await render()
  expect(container.querySelector('[role="alert"]')?.textContent).toContain('AUTH_REQUIRED')
  await enter(code); await click('重试加载导入记录')
  expect(api.importBuild).not.toHaveBeenCalled()
  expect(api.listBuilds).toHaveBeenCalledTimes(2)
  await click('导入构筑')
  expect(api.importBuild).toHaveBeenCalledTimes(1)
})

it('deletes only after confirmation and switches to the remaining build', async () => {
  api.listBuilds.mockResolvedValue(success({items: [build, {...build, id: 'build-b', title: '另一构筑'}]}))
  api.deleteBuild.mockResolvedValue(success({deleted: true}))
  await act(async () => root.render(createElement(WebPoe2, {auth: {kind: 'web', csrfToken: 'csrf'}})))
  const remove = () => container.querySelector<HTMLButtonElement>('[aria-label="删除构筑：测试 BD"]')!
  await act(async () => remove().click())
  expect(api.deleteBuild).not.toHaveBeenCalled()
  await act(async () => button('取消').click())
  expect(remove()).toBeTruthy()
  await act(async () => remove().click())
  await act(async () => button('确认删除').click())
  expect(api.deleteBuild).toHaveBeenCalledWith(build.id, {kind: 'web', csrfToken: 'csrf'})
  expect(remove()).toBeNull()
  expect(container.querySelector('[aria-pressed="true"]')?.textContent).toContain('另一构筑')
})

it('keeps the build on deletion failure and shows the error', async () => {
  api.listBuilds.mockResolvedValue(success({items: [build]}))
  api.deleteBuild.mockResolvedValue({fromFallback: true, problemCode: '删除失败'})
  await act(async () => root.render(createElement(WebPoe2, {auth: {kind: 'web', csrfToken: 'csrf'}})))
  await act(async () => container.querySelector<HTMLButtonElement>('[aria-label="删除构筑：测试 BD"]')!.click())
  await act(async () => button('确认删除').click())
  expect(container.querySelector('[aria-label="删除构筑：测试 BD"]')).toBeTruthy()
  expect(container.querySelector('[role="alert"]')?.textContent).toContain('删除失败')
})

it('copies the exact build ID and reports clipboard failure', async () => {
  const writeText = vi.fn().mockResolvedValue(undefined)
  vi.stubGlobal('navigator', {clipboard: {writeText}})
  api.listBuilds.mockResolvedValue(success({items: [build]}))
  await render()
  expect(container.querySelector('[aria-label="已解析角色"] code')?.textContent).toBe(build.id)
  await click('复制 ID')
  expect(writeText).toHaveBeenCalledWith(build.id)
  expect(container.textContent).toContain('已复制，可粘贴到鸡哥对话中')
  writeText.mockRejectedValueOnce(new Error('denied'))
  await click('复制 ID')
  expect(container.textContent).toContain('复制失败，请选中构筑 ID 手动复制')
})

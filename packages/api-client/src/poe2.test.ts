import {expect, it, vi} from 'vitest'
import {createPoe2Client} from './poe2'
import type {ApiTransport, RequestOptions} from './transport'

it('keeps POE2 operations inside the configured Candidate and rejects fake completed results', async () => {
  vi.stubGlobal('__WOW_API_V2_PREFIX__', '/api/v2-poe2-candidate')
  const calls: Array<{path: string; options: RequestOptions<unknown>}> = []
  const transport: ApiTransport = {
    async request(path, options) {
      calls.push({path, options: options as RequestOptions<unknown>})
      return {payload: options.fallback(), fromFallback: true, error: ''}
    },
    requestSse() {return {abort() {}}},
  }
  try {
    const client = createPoe2Client(transport)
    const auth = {kind: 'web' as const, csrfToken: 'csrf'}
    await client.calculate({buildId: 'build', changes: {}, idempotencyKey: 'stable-request'}, auth)
    await client.exportBuild('build/one', auth)
    expect(calls.map(call => call.path)).toEqual(['/api/v2-poe2-candidate/poe2/jobs', '/api/v2-poe2-candidate/poe2/builds/build%2Fone/export'])
    expect(calls[0]?.options.auth).toEqual(auth)
    expect(calls[0]?.options.data).toEqual({buildId: 'build', changes: {}, idempotencyKey: 'stable-request'})
    expect(calls[0]?.options.validate?.({status: 'succeeded', result: {stats: {Life: 100}}})).toBe(false)
    await client.importBuild({source: 'share-code', idempotencyKey: 'stable-import'}, auth)
    expect(calls[2]?.options.data).toEqual({source: 'share-code', idempotencyKey: 'stable-import'})
    expect(calls[2]?.path).toBe('/api/v2-poe2-candidate/poe2/build-imports')
    const queued = {id: 'request', status: 'queued', build: null, errorCode: null}
    expect(calls[2]?.options.validate?.(queued)).toBe(true)
    expect(calls[2]?.options.validate?.({...queued, status: 'succeeded'})).toBe(false)
    expect(calls[2]?.options.validate?.({...queued, userId: 'private'})).toBe(false)
    expect(calls[2]?.options.validate?.({...queued, status: 'failed', errorCode: 'POE2_ENGINE_BUSY'})).toBe(true)
    await client.getTree('build/one', auth, 'job/one')
    expect(calls[3]?.path).toBe('/api/v2-poe2-candidate/poe2/builds/build%2Fone/tree?jobId=job%2Fone')
    expect(calls[3]?.options.auth).toEqual(auth)
    expect(calls[3]?.options.timeoutMs).toBe(65000)
    await client.getBuildImport('request/one', auth)
    expect(calls[4]?.path).toBe('/api/v2-poe2-candidate/poe2/build-imports/request%2Fone')
    expect(calls[4]?.options.auth).toEqual(auth)
    await client.listBuilds(auth)
    expect(calls[5]?.options.validate?.({items: []})).toBe(true)
    expect(calls[5]?.options.validate?.({items: [], pendingImport: queued})).toBe(true)
    expect(calls[5]?.options.validate?.({items: [], pendingImport: {...queued, userId: 'other'}})).toBe(false)
    expect(calls[5]?.options.validate?.({items: [], pendingImport: {...queued, status: 'succeeded'}})).toBe(false)
    const item = {id: 'job', buildId: 'b', changes: {}, status: 'queued', errorCode: null, result: null,
      createdAt: '2026-09-18T00:00:00Z', updatedAt: '2026-09-18T00:00:00Z'}
    await client.listJobs('b', auth)
    const first = {items: [item], baselineJobId: null, nextCursor: 'job'}
    expect(calls[6]?.options.validate?.(first)).toBe(true)
    expect(calls[6]?.options.validate?.({...first, baselineJobId: 'job'})).toBe(false)
    expect(calls[6]?.options.validate?.({...first, nextCursor: 'elsewhere'})).toBe(false)
    expect(calls[6]?.options.validate?.({...first, items: [{...item, buildId: 'other'}]})).toBe(false)
    await client.listJobs('b', auth, 'job/1')
    expect(calls[7]?.path).toBe('/api/v2-poe2-candidate/poe2/jobs?buildId=b&cursor=job%2F1')
    expect(calls[7]?.options.validate?.({items: [item], nextCursor: null})).toBe(true)
    expect(calls[7]?.options.validate?.(first)).toBe(false)
    expect(calls[0]?.options.validate?.({id: 'j', buildId: 'b', changes: {}, status: 'queued', errorCode: null,
      result: null, createdAt: '2026-09-18T00:00:00Z', updatedAt: '2026-09-18T00:00:00Z'})).toBe(true)
  } finally {vi.unstubAllGlobals()}
})

export interface Poe2TreeNode {
  id: number
  x: number
  y: number
  name: string
  stats: string[]
  originalName?: string
  originalStats?: string[]
  type: string
  ascendancy: string
  allocated: boolean
  allocation: number
  icon: string
  size: number
}
export interface Poe2TreeEdge {
  from: number
  to: number
  arc?: {x: number; y: number; radius: number; start: number; sweep: number}
}
export interface Poe2Tree {
  buildId: string
  jobId?: string | null
  treeVersion: string
  engineVersion: string
  inputSha256: string
  className: string
  ascendancy: string
  secondaryAscendancy: string
  weaponSetCount?: 2 | 3
  nodes: Poe2TreeNode[]
  edges: Poe2TreeEdge[]
}
const treeReleases = [
  {engine: 'v0.28.0@e149e23ace8f0af29a50b385d0703c28b3b74701', tree: '1_0', label: '正式版 1.0'},
  {engine: 'v0.27.0@fe64d19f40608af7595d4a737441c7651aa33e2f', tree: '1_0', label: '正式版 1.0'},
  {engine: 'v0.26.0@3d6df1a6600976d50131baa5698e606f31e51db5', tree: '1_0', label: '正式版 1.0'},
  {engine: 'v0.23.1@7d6f530cbdab20389ff8bc6ba97a37ac27f74e41', tree: '0_5', label: '抢先体验 0.5'},
] as const

export function poe2TreeRelease(engineVersion: string, treeVersion: string) {
  const release = treeReleases.find(row => row.engine === engineVersion && row.tree === treeVersion)
  if (!release) return undefined
  return {commit: release.engine.slice(release.engine.indexOf('@') + 1), label: release.label}
}

export function poe2BuildVersion(build: {engineVersion: string; summary: Record<string, unknown>; gameVersion: string}): string {
  const tree = String(build.summary['treeVersion'] || build.gameVersion || '')
  return poe2TreeRelease(build.engineVersion, tree)?.label ?? (tree ? '树版本 ' + tree.replace('_', '.') : '树版本未标记')
}
const record = (v: unknown): v is Record<string, unknown> => !!v && typeof v === 'object' && !Array.isArray(v)
const finite = (v: unknown): v is number => typeof v === 'number' && Number.isFinite(v)
const integer = (v: unknown): v is number => finite(v) && Number.isInteger(v) && v >= 0
export function isPoe2Tree(v: unknown): v is Poe2Tree {
  if (!record(v) || ['userId', 'user_id', 'ownerId'].some(key => key in v)
    || !['buildId', 'treeVersion', 'engineVersion', 'inputSha256', 'className', 'ascendancy', 'secondaryAscendancy'].every(k => typeof v[k] === 'string')
    || !/^[a-f0-9]{64}$/u.test(String(v['inputSha256']))
    || !Array.isArray(v['nodes']) || !v['nodes'].length || v['nodes'].length > 20000 || !Array.isArray(v['edges']) || v['edges'].length > 50000) return false
  const count = v['weaponSetCount'] === undefined ? 2 : v['weaponSetCount']
  if (count !== 2 && count !== 3) return false
  if (count === 3 && (v['treeVersion'] !== '1_0' || !poe2TreeRelease(String(v['engineVersion']), v['treeVersion']))) return false
  if (!v['nodes'].every(n => record(n) && integer(n['id']) && finite(n['x']) && finite(n['y'])
    && ['name', 'type', 'ascendancy', 'icon'].every(k => typeof n[k] === 'string')
    && Array.isArray(n['stats']) && n['stats'].every(s => typeof s === 'string')
    && (n['originalName'] === undefined || typeof n['originalName'] === 'string')
    && (n['originalStats'] === undefined || Array.isArray(n['originalStats']) && n['originalStats'].every(s => typeof s === 'string'))
    && typeof n['allocated'] === 'boolean' && integer(n['allocation']) && n['allocation'] <= count
    && finite(n['size']) && n['size'] > 0)) return false
  const ids = new Set(v['nodes'].map(n => n.id as number))
  if (ids.size !== v['nodes'].length) return false
  return v['edges'].every(e => {
    if (!record(e) || !integer(e['from']) || !integer(e['to']) || !ids.has(e['from']) || !ids.has(e['to'])) return false
    if (!('arc' in e)) return true
    const arc = e['arc']
    return record(arc) && ['x', 'y', 'radius', 'start', 'sweep'].every(k => finite(arc[k])) && Number(arc['radius']) > 0
  })
}
export const treeNodesForView = (tree: Poe2Tree, ascendancy: string): Poe2TreeNode[] => tree.nodes.filter(node => node.ascendancy === ascendancy)
export const nodeIsAllocated = (node: Poe2TreeNode, weapon: number): boolean => node.allocated && (weapon === 0 || node.allocation === 0 || node.allocation === weapon)

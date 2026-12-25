import {expect, it} from 'vitest'
import {isPoe2Tree, treeNodesForView, nodeIsAllocated, poe2BuildVersion, poe2TreeRelease} from './poe2-tree'

const node = {id: 1, x: 0, y: 10, name: 'Strength', stats: ['+5 Strength'], type: 'Normal', ascendancy: '', allocated: true, allocation: 1, icon: '', size: 40}
const tree = {buildId: 'b', engineVersion: 'pinned', inputSha256: 'a'.repeat(64), treeVersion: '0_5', className: 'Mercenary', ascendancy: 'Gemling Legionnaire', secondaryAscendancy: '', nodes: [node], edges: []}
it('rejects invalid geometry and unknown allocation modes at the transport boundary', () => {
  expect(isPoe2Tree(tree)).toBe(true)
  expect(isPoe2Tree({...tree, nodes: [{...node, x: Infinity}]})).toBe(false)
  expect(isPoe2Tree({...tree, nodes: [{...node, allocation: 3}]})).toBe(false)
  expect(isPoe2Tree({...tree, edges: [{from: 1, to: 999}]})).toBe(false)
})
it('filters ascendancy without confusing weapon groups or dropping common points', () => {
  const asc = {...node, id: 2, ascendancy: 'Gemling Legionnaire', allocation: 0}
  expect(treeNodesForView({...tree, nodes: [node, asc]}, '')).toEqual([node])
  expect(treeNodesForView({...tree, nodes: [node, asc]}, 'Gemling Legionnaire')).toEqual([asc])
  expect(nodeIsAllocated(node, 2)).toBe(false)
  expect(nodeIsAllocated(node, 1)).toBe(true)
  expect(nodeIsAllocated(asc, 2)).toBe(true)
})
it('binds the third weapon set and icon atlas to the verified release', () => {
  const engineVersion = 'v0.26.0@3d6df1a6600976d50131baa5698e606f31e51db5'
  const legacy = 'v0.23.1@7d6f530cbdab20389ff8bc6ba97a37ac27f74e41'
  const third = {...node, allocation: 3}
  const current = {...tree, treeVersion: '1_0', engineVersion, weaponSetCount: 3, nodes: [third]}
  const previous = 'v0.27.0@fe64d19f40608af7595d4a737441c7651aa33e2f'
  const latest = 'v0.28.0@e149e23ace8f0af29a50b385d0703c28b3b74701'
  for (const version of [engineVersion, previous, latest]) {
    expect(isPoe2Tree({...current, engineVersion: version})).toBe(true)
    expect(poe2TreeRelease(version, '1_0')?.commit).toBe(version.split('@')[1])
    expect(poe2TreeRelease(version, '0_5')).toBeUndefined()
  }
  expect(isPoe2Tree({...current, weaponSetCount: 2})).toBe(false)
  expect(isPoe2Tree({...current, treeVersion: '0_5', engineVersion: legacy})).toBe(false)
  expect(isPoe2Tree({...current, nodes: [{...third, allocation: 4}]})).toBe(false)
  expect(nodeIsAllocated(third, 2)).toBe(false)
  expect(nodeIsAllocated(third, 3)).toBe(true)
  expect(poe2TreeRelease(legacy, '0_5')?.commit).toBe(legacy.split('@')[1])
  expect(poe2TreeRelease('wrong-' + legacy, '0_5')).toBeUndefined()
  expect(poe2TreeRelease(legacy, '1_0')).toBeUndefined()
  expect(poe2BuildVersion({engineVersion, summary: {treeVersion: '1_0'}, gameVersion: '0_5'})).toBe('正式版 1.0')
})

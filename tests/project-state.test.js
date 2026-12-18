const assert = require('node:assert/strict')
const { createHash } = require('node:crypto')
const fs = require('node:fs')
const path = require('node:path')
const test = require('node:test')

const { classifyPath, loadRules } = require('../scripts/build-chickenbro-simc-refactor-inventory')

const repositoryRoot = path.resolve(__dirname, '..')
const readJson = (relativePath) => JSON.parse(fs.readFileSync(path.join(repositoryRoot, relativePath), 'utf8'))
const exists = (relativePath) => fs.existsSync(path.join(repositoryRoot, relativePath))

const activePlans = [
  'docs/superpowers/plans/2026-09-02-chickenbro-simc-rebuild-01-control-plane.md',
  'docs/superpowers/plans/2026-09-02-chickenbro-simc-rebuild-02-identity-data.md',
  'docs/superpowers/plans/2026-09-02-chickenbro-simc-rebuild-03-chat.md',
  'docs/superpowers/plans/2026-09-02-chickenbro-simc-rebuild-04-simc.md',
  'docs/superpowers/plans/2026-09-02-chickenbro-simc-rebuild-05-dual-client-migration-cutover.md',
  'docs/superpowers/plans/2026-09-02-chickenbro-simc-rebuild-06-legacy-retirement.md',
]

test('project state names the approved Web-only QQ dual-game product', () => {
  const state = readJson('docs/project-state.json')

  assert.equal(state.schemaVersion, 2)
  assert.equal(state.activeMilestone, 'chickenbro_web_only_qq')
  assert.deepEqual(state.targetProduct.businessDomains, ['chickenbro_chat', 'simc', 'poe2'])
  assert.deepEqual(state.targetProduct.clients, ['web'])
  assert.equal(state.targetProduct.identityOwner, 'identity.users.id')
  assert.match(state.targetProduct.identityContract, /internal user_id/)
  assert.deepEqual(state.targetProduct.implementationPlans, ['docs/plans/2026-09-09-web-only-qq.md', 'docs/plans/2026-09-18-poe2-dual-module.md'])
  assert.deepEqual(state.historicalRebuild.targetProduct.implementationPlans, activePlans)
  assert.equal(state.targetProduct.candidateDatabaseProvisioningAuthorized, false)
  assert.ok(activePlans.every(exists))

  const serialized = JSON.stringify(state)
  for (const removedDomain of ['news_content', 'equipment_catalog', 'talent_graph', 'websim_sync']) {
    assert.equal(serialized.includes(removedDomain), false, removedDomain)
  }
})

test('dual-game release evidence matches the recorded deployment and archived files', () => {
  const { currentDelivery, currentProduction } = readJson('docs/project-state.json')
  const folder = path.dirname(currentProduction.evidence)
  const verifyFile = (name, expected) => {
    const data = fs.readFileSync(path.join(repositoryRoot, folder, name))
    assert.equal(createHash('sha256').update(data).digest('hex'), expected, name)
    return data.toString('utf8')
  }
  const receipt = JSON.parse(verifyFile('release.json', currentProduction.receiptSha256))
  assert.equal(currentDelivery.evidence, currentProduction.evidence)
  assert.equal(path.basename(receipt.app), currentProduction.releaseDirectory)
  assert.equal(receipt.baseGit, currentProduction.baseGit)
  assert.equal(receipt.manifestSha256, currentProduction.manifestSha256)
  assert.equal(receipt.overlaySha256, currentProduction.overlaySha256)
  assert.equal(receipt.runtimeFiles, currentProduction.runtimeFilesMatched)
  assert.equal(receipt.production.files, currentProduction.publicWebFilesMatched)
  assert.equal(receipt.productionDatabaseMigration, currentProduction.webProductionMigration)
  assert.equal(receipt.model.slug, currentDelivery.codex.model)
  assert.equal(receipt.model.effort, currentDelivery.codex.reasoningEffort)
  assert.equal(receipt.model.revision, currentDelivery.codex.runtimeRevision)
  assert.equal(receipt.model.cli, currentDelivery.codex.version)
  assert.equal(new Set(receipt.model.services).size, currentDelivery.codex.verifiedProcesses)
  assert.equal(receipt.observation.samples.length, currentProduction.readinessSamples)
  assert.ok(receipt.observation.samples.every(sample => sample.allReady))

  // Verify the archived manifests. Working files can change after the recorded release.
  const manifests = currentProduction.releaseManifests
  const runtime = verifyFile(manifests.runtime, currentProduction.runtimeSha256)
  const paths = runtime.trim().split('\n').map(line => {
    assert.match(line, /^[a-f0-9]{64}  (?:server\/|packages\/domain\/src\/poe2-terms)/)
    return line.slice(66)
  })
  assert.equal(paths.length, receipt.runtimeFiles)
  assert.equal(new Set(paths).size, paths.length)
  for (const [name, revision] of Object.entries(currentProduction.runtimeBaseSources)) {
    assert.ok(paths.includes(name))
    assert.match(revision, /^[0-9a-f]{40}$/)
  }
  const overlay = verifyFile(manifests.overlay, receipt.overlaySha256)
  assert.equal(overlay.trim().split('\n').length, receipt.overlayFiles)
  for (const site of ['candidate', 'production']) {
    const manifest = verifyFile(manifests[site], receipt[site].filesSha256)
    assert.equal(manifest.trim().split('\n').length, receipt[site].files)
  }
  for (const [name, digest] of Object.entries(receipt.executors)) verifyFile(name, digest)
})

test('reviewed Web release retains its direct parent and binds business checks to the promoted version', () => {
  const state = readJson('docs/project-state.json')
  const folder = 'artifacts/verification/2026-12-18-game-review'
  const receipt = readJson(folder + '/release.json')
  const parent = state.production20261218Review
  const previous = fs.readFileSync(path.join(repositoryRoot, path.dirname(parent.evidence), 'release.json'))
  assert.equal(createHash('sha256').update(previous).digest('hex'), parent.receiptSha256)
  const preceding = JSON.parse(previous)
  assert.equal(receipt.parentManifest, preceding.manifestSha256)
  assert.equal(preceding.parentManifest, state.production20261218Refresh.manifestSha256)
  assert.equal(state.productSurfaces.web.releaseId, receipt.overlaySha256)
  assert.equal(state.productSurfaces.web.previousReleaseId, preceding.overlaySha256)
  assert.equal(preceding.errorsAfterActivation, 1)
  assert.deepEqual(receipt.candidate.overlap.map(row => row.level), [90, 85, 90, 85])
  assert.ok(receipt.candidate.overlap.every(row => row.code === 'OK' && row.nodes > 0))
  assert.equal(path.basename(receipt.priorApp), parent.releaseDirectory)
  assert.equal(receipt.recovery.candidateOfflineDrill, true)
  assert.equal(receipt.recovery.oldReleaseRetained, true)
  assert.ok(Date.parse(receipt.candidateVerifiedUTC) < Date.parse(receipt.servingVerifiedUTC))
  assert.equal(receipt.sessionsRevoked, true)
  assert.equal(receipt.observation.errors, 0)
  assert.equal(receipt.observation.sameProcesses, true)
  assert.equal(receipt.observation.queuesEmpty, true)
  assert.ok(receipt.observation.duration >= 60 && receipt.observation.maxSeconds < 5)
  for (const target of [receipt.candidate, receipt.production]) {
    assert.deepEqual(target.touch.map(row => row.width), [390, 844])
    assert.ok(target.touch.every(row => row.focus && row.weapon && row.search && row.clear))
    const turns = new Map(target.chat.map(item => [item.case, item]))
    assert.ok(['classic', 'follow', 'link', 'retail', 'nonlive', 'poe2', 'simc'].every(key => turns.get(key)?.status === 'succeeded'))
    assert.equal(turns.get('classic').researchHash, turns.get('link').researchHash)
    assert.notEqual(turns.get('classic').researchHash, turns.get('nonlive').researchHash)
    assert.ok(target.simc.length === 3 && target.simc.every(row => row.metric > 0 && row.config === 'verified'))
    assert.equal(target.previous.simc.samePositiveMetric, true)
    for (const [tree, groups] of [['0_5', 2], ['1_0', 3]]) {
      assert.equal(target.pob.find(item => item.tree === tree)?.weaponSets, groups)
      assert.equal(target.previous[tree].treeMatchesExport, true)
      assert.equal(target.initialRelease[tree].treeMatchesExport, true)
      assert.equal(target.previous[tree].secondOwnerDenied, true)
      for (const width of [1440, 390, 844]) {
        const view = target.browser.find(item => item.tree === tree && item.width === width)
        assert.equal(view?.sets, groups)
        if (tree === '1_0') assert.equal(view.roundTrip, true)
      }
    }
  }
})

test('project state records the accepted production boundary and completed local/cloud cleanup', () => {
  const state = readJson('docs/project-state.json')

  assert.equal(state.delivery.phase1, 'local_verified')
  assert.equal(state.delivery.phase2, 'whitelist_recovery_verified_capacity_gate_open')
  assert.equal(state.delivery.phase3, 'local_verified')
  assert.equal(state.delivery.phase4, 'local_verified')
  assert.equal(state.delivery.phase5, 'production_accepted_write_verified')
  assert.equal(state.delivery.phase6, 'local_and_cloud_cleanup_complete')
  assert.deepEqual(state.refactorEvidence.localCleanupDryRun, {
    deletable: 0,
    retained: 273,
    blocked: 2588,
    review: 1,
    phase5Accepted: true,
  })
  assert.deepEqual(state.refactorEvidence.cloudCleanupDryRun, {
    total: 113,
    ready: 113,
    blocked: 0,
    unresolvedRequiredTargets: 0,
  })
  assert.equal(state.gates.productionCutoverReady, true)
  assert.equal(state.gates.destructiveCleanupReady, true)
  assert.equal(state.gates.finalUserAcceptance, 'passed')
  assert.deepEqual(state.gates.cleanupPrerequisites, [
    'whitelist_migration_restore_verified',
    'candidate_capacity_gate_passed',
    'production_dual_client_acceptance_passed',
    'first_new_write_reconciled',
    'stable_production_health',
    'no_independent_backup_direct_delete_authorized',
    'cloud_cleanup_result_applied',
    'fresh_post_cleanup_inventory_reachable',
    'local_cleanup_result_applied',
    'post_cleanup_runtime_smoke_passed',
    'final_main_origin_production_parity_verified',
  ])
  assert.deepEqual(state.gates.capacityPreCleanup, {
    authorized: false,
    exactRejectedDatabaseCount: 4,
    completedDatabaseCount: 4,
    remainingDatabaseCount: 0,
    requiresPhase5Acceptance: false,
    requiresWhitelistRestoreVerification: true,
    protectsWowTest: true,
  })
})

test('all execution authorities and refactor evidence are explicit existing files', () => {
  const state = readJson('docs/project-state.json')
  const authorities = Object.values(state.executionAuthority)
  const evidence = Object.values(state.refactorEvidence).filter((value) => typeof value === 'string' && value.includes('/'))

  for (const relativePath of [...authorities, ...evidence]) {
    assert.equal(exists(relativePath), true, relativePath)
  }
  assert.equal(
    state.refactorEvidence.capacityGate,
    'post_cleanup_complete',
  )
  assert.deepEqual(state.refactorEvidence.targetIdentity, {
    provider: 'tencent_cvm',
    instanceId: 'ins-93tgv1rb',
    region: 'ap-shanghai',
    zone: 'ap-shanghai-2',
    publicAddress: '124.223.51.33',
    sshTarget: 'wow-lighthouse',
    refreshRequiredBeforeApply: true,
  })
  assert.equal(state.refactorEvidence.localCleanupApplyAllowed, true)
  assert.equal(state.refactorEvidence.capacityPreCleanupApplyAllowed, false)
  assert.equal(state.refactorEvidence.cloudCleanupApplyAllowed, true)
})

test('every local link in retained Markdown resolves to another retained path', () => {
  const rules = loadRules(path.join(repositoryRoot, 'docs/refactor/chickenbro-simc-disposition-rules.json'))
  const retainedMarkdown = [
    'README.md',
    'docs/README.md',
    'docs/harness.md',
    'docs/roadmap.md',
    'docs/roadmap/ideas.md',
    'docs/verification-matrix.md',
    'docs/chickenbro-simc-architecture.md',
    'docs/chickenbro-simc-production-runbook.md',
    'docs/plans/README.md',
    ...activePlans,
    'docs/superpowers/specs/2026-09-02-chickenbro-simc-total-rebuild-design.md',
  ]

  for (const sourcePath of retainedMarkdown) {
    assert.equal(exists(sourcePath), true, sourcePath)
    const source = fs.readFileSync(path.join(repositoryRoot, sourcePath), 'utf8')
    for (const match of source.matchAll(/\[[^\]]+\]\(([^)]+)\)/g)) {
      const target = match[1].trim().split('#', 1)[0]
      if (!target || /^(?:https?:|mailto:)/.test(target)) continue
      const resolved = path.posix.normalize(path.posix.join(path.posix.dirname(sourcePath), target))
      assert.equal(exists(resolved), true, `${sourcePath} -> ${target}`)
      assert.equal(classifyPath(resolved, rules).disposition, 'keep', `${sourcePath} -> ${target}`)
    }
  }
})

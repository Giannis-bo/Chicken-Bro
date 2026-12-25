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
  const { delivery20261218Final: currentDelivery, production20261218Final: currentProduction } = readJson('docs/project-state.json')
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
  assert.equal(state.production20261218Final.overlaySha256, receipt.overlaySha256)
  assert.equal(state.production20261218Review.overlaySha256, preceding.overlaySha256)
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

test('architecture release binds tested sources, deployed packages, site health and rollback evidence', () => {
  const state = readJson('docs/project-state.json')
  const record = state.production20261221Architecture
  const folder = path.dirname(record.evidence)
  function verified(name, sha) {
    const bytes = fs.readFileSync(path.join(repositoryRoot, folder, name))
    assert.equal(createHash('sha256').update(bytes).digest('hex'), sha, name)
    return JSON.parse(bytes)
  }
  const receipt = verified('release.json', record.receiptSha256)
  const delivery = verified('delivery.json', receipt.deliveryPin)
  assert.equal(record.deliveryPin, receipt.deliveryPin)
  assert.equal(record.releaseDirectory, receipt.label)
  assert.equal(record.implementationCommit, delivery.sourceCommit)
  assert.equal(receipt.sourceCommit, delivery.sourceCommit)
  assert.equal(receipt.pushedBeforeDeployment, record.baseGit)
  assert.equal(state.delivery20261221Architecture.evidence, record.evidence)
  assert.equal(state.surfaces20261221Guidance.web.previousReleaseId, receipt.deliveryPin)
  assert.equal(record.previousReleaseId, state.production20261218Final.overlaySha256)
  assert.equal(receipt.parentManifest, state.production20261218Final.manifestSha256)
  assert.equal(record.manifestSha256, receipt.releasePin)
  assert.match(receipt.pushedBeforeDeployment, /^[a-f0-9]{40}$/)
  const tools = receipt.toolSources
  assert.equal(Object.keys(tools).length, 19)
  assert.equal(createHash('sha256').update(JSON.stringify(tools)).digest('hex'), receipt.toolManifestSha256)
  for (const [file, expected] of Object.entries(tools)) {
    if (file === folder + '/browser_release.cjs') assert.equal(expected, receipt.browserHarness.originalSha256)
    else if (file === folder + '/accept_release.py') assert.equal(expected, receipt.guidanceHarness.originalSha256)
    else assert.equal(createHash('sha256').update(fs.readFileSync(path.join(repositoryRoot, file))).digest('hex'), expected, file)
  }
  assert.match(receipt.executor.sha256, /^[a-f0-9]{64}$/)
  const browser = fs.readFileSync(path.join(repositoryRoot, folder, 'browser_release.cjs'))
  assert.equal(createHash('sha256').update(browser).digest('hex'), receipt.browserHarness.driverSha256)
  assert.match(receipt.browserHarness.executor.sha256, /^[a-f0-9]{64}$/)
  const acceptance = fs.readFileSync(path.join(repositoryRoot, folder, 'accept_release.py'))
  assert.equal(createHash('sha256').update(acceptance).digest('hex'), receipt.guidanceHarness.driverSha256)
  const guidanceChecks = receipt.guidanceHarness.samples.filter(s => s.kind === 'acceptance')
  assert.equal(guidanceChecks.length, 1)
  assert.equal(guidanceChecks[0].modelCalls, 1)
  assert.equal(guidanceChecks[0].status, 'ready')
  assert.equal(guidanceChecks[0].timeoutSeconds, 20)
  assert.equal(guidanceChecks[0].configuredProxyFlags, true)
  assert.match(receipt.releasePin, /^[a-f0-9]{64}$/)
  assert.equal(receipt.model.revision, state.delivery20261221Architecture.codex.runtimeRevision)
  assert.equal(receipt.model.slug, state.delivery20261221Architecture.codex.model)
  assert.equal(receipt.model.effort, state.delivery20261221Architecture.codex.reasoningEffort)
  const units = new Set()
  for (const name of ['production', 'candidate', 'qqbot']) {
    const service = receipt.targets[name]
    assert.equal(service.target, name)
    assert.equal(receipt.servicesRechecked[name].errors, 0)
    assert.equal(receipt.servicesRechecked[name].terminalInconsistent, 0)
    assert.equal(receipt.servicesRechecked[name].restarts, 0)
    assert.equal(path.basename(service.backend), receipt.label)
    assert.equal(service.services.length, 2)
    for (const unit of service.services) units.add(unit)
    assert.equal(service.recovery.verified, true)
    assert.ok(service.recovery.tables >= 20)
    assert.equal(service.migration0022, name === 'qqbot' ? 0 : 1)
    assert.equal(service.observed.errorsSinceStart, 0)
    assert.equal(service.observed.samples, 11)
    assert.equal(service.observed.latencyMs.length, service.observed.samples)
    assert.ok(service.observed.durationSeconds >= 60 && service.observed.maxLatencyMs < 3000)
    assert.equal(service.observed.maxLatencyMs, Math.max(...service.observed.latencyMs))
    assert.ok(service.sameProcesses && service.noRestarts && service.emptyQueues)
    if (name === 'qqbot') {
      assert.equal(state.surfaces20261221Guidance.officialQqBot.previousCloudDirectory, service.backend)
      assert.equal(service.approvedGroupCount, 2)
      assert.ok(service.queryOnly && service.toolFreeGuidance && !service.testMessagesSent)
      continue
    }
    assert.equal(path.basename(service.h5), receipt.label + '-' + name)
    assert.ok(service.sessionsRevoked && service.previousHistory && service.secondOwnerDenied)
    assert.deepEqual(service.simc.map(row => row.case), ['single','multi','talent'])
    assert.ok(service.simc.every(row => row.metric > 0 && row.config === 'verified'))
    for (const [tree, sets] of [['0_5',2],['1_0',3]]) {
      const row = service.pob.find(item => item.tree === tree)
      assert.equal(row.weaponSets, sets)
      assert.ok(row.dps.baseline > 0 && row.dps.candidate > 0 && row.dps.delta !== 0)
      for (const width of [1440,390,844]) {
        const view = service.browser.find(item => item.tree === tree && item.width === width)
        assert.equal(view.sets, sets)
        assert.equal(view.overflow, false)
        if (sets === 3) assert.equal(view.exportChecked, true)
      }
    }
    for (const game of ['wow','poe2']) {
      const chat = service.chat.find(item => item.game === game)
      assert.equal(chat.status, 'succeeded')
      assert.equal(chat.event, 'completed')
      assert.equal(chat.revision, receipt.model.revision)
      assert.ok(chat.deltas > 0 && chat.tools.some(([, state]) => state === 'completed'))
    }
  }
  assert.equal(units.size, state.delivery20261221Architecture.codex.verifiedProcesses)
  assert.equal(receipt.publicWebFilesMatched, Object.keys(delivery.production).length)
  assert.equal(receipt.publicEntryPointsMatched, 3)
  assert.equal(receipt.publicReadiness.status, 'ready')
  assert.equal(receipt.publicReadiness.stale, false)
  assert.equal(receipt.publicReadiness.cacheControlNoStore, true)
  for (const component of ['worker_chat', 'worker_simc', 'worker_poe2', 'worker_poe2_import']) {
    assert.equal(receipt.publicReadiness.components[component], 'ready')
  }
  for (const route of ['/', '/simc', '/poe2']) assert.equal(receipt.routes[route], 200)
  for (const route of ['/poe2-candidate/', '/poe2-candidate/api/v2/poe2/builds']) assert.equal(receipt.routes[route], 404)
  for (const route of ['/test/', '/web-candidate/', '/api/v2-candidate/']) assert.equal(receipt.routes[route], 410)
  assert.equal(receipt.publicWebFilesMatched, record.publicWebFilesMatched)
  assert.equal(Object.keys(delivery.web).length, record.runtimeFilesMatched)
  assert.equal(Object.keys(delivery.qqbot).length, record.officialRuntimeFilesMatched)
  assert.ok(receipt.drill.workerOffline && receipt.drill.previousVerified && receipt.drill.idempotentReplay)
  assert.deepEqual(receipt.drill.resumedAttempts, { import: 1, calculation: 1 })
  assert.ok(Date.parse(receipt.targets.candidate.observed.observedAt) < Date.parse(receipt.targets.production.activatedAt))
  assert.equal(receipt.manualPostReleaseAcceptance, 'not_claimed')
})

test('guidance and Chinese reports are verified against the deployed package and direct predecessor', () => {
  const state = readJson('docs/project-state.json')
  const record = state.production20261221Guidance
  const previous = state.production20261221Architecture
  const folder = path.dirname(record.evidence)
  const hash = bytes => createHash('sha256').update(bytes).digest('hex')
  function readVerified(name, digest) {
    const bytes = fs.readFileSync(path.join(repositoryRoot, folder, name))
    assert.equal(hash(bytes), digest, name)
    return JSON.parse(bytes)
  }
  const receipt = readVerified('release.json', record.receiptSha256)
  const delivery = readVerified('delivery.json', receipt.deliveryPin)
  const checks = readVerified('checks.json', receipt.preReleaseSha256)
  const matrix = readVerified('coverage.json', receipt.coverageSha256)
  const predecessor = readJson(path.dirname(previous.evidence) + '/delivery.json')
  const surfaces = state.surfaces20261221Guidance
  assert.equal(record.evidence, state.delivery20261221Guidance.evidence)
  assert.equal(receipt.label, record.releaseDirectory)
  assert.equal(receipt.releasePin, record.manifestSha256)
  assert.equal(receipt.parentManifest, previous.manifestSha256)
  assert.equal(delivery.parentDelivery, previous.deliveryPin)
  assert.equal(receipt.parentDelivery, surfaces.web.previousReleaseId)
  assert.equal(receipt.deliveryPin, surfaces.web.releaseId)
  assert.equal(receipt.deliveryPin, record.deliveryPin)
  assert.equal(receipt.review.decision, 'approved')
  assert.equal(receipt.review.approvedRevision, receipt.pushedBeforeDeployment)
  assert.equal(record.baseGit, receipt.pushedBeforeDeployment)
  assert.equal(record.implementationCommit, delivery.sourceCommit)
  assert.equal(receipt.sourceCommit, checks.sourceCommit)
  assert.equal(receipt.sourceCommit, delivery.sourceCommit)
  assert.equal(checks.deliverySha256, receipt.deliveryPin)
  assert.equal(receipt.model.revision, state.delivery20261221Guidance.codex.runtimeRevision)
  assert.equal(hash(JSON.stringify(receipt.toolSources)), receipt.toolManifestSha256)
  for (const [file, expected] of Object.entries(receipt.toolSources)) {
    const actual = hash(fs.readFileSync(path.join(repositoryRoot, file)))
    if (file === folder + '/browser_reports.cjs') {
      assert.equal(expected, receipt.browserHarness.originalSha256)
      assert.equal(actual, receipt.browserHarness.driverSha256)
    } else assert.equal(actual, expected, file)
  }
  for (const key of ['web', 'qqbot']) {
    const paths = Object.keys(delivery[key])
    assert.equal(paths.length, key === 'web' ? record.runtimeFilesMatched : record.officialRuntimeFilesMatched)
    assert.equal(paths.filter(file => delivery[key][file] !== predecessor[key][file]).length, key === 'web' ? 15 : 6)
  }
  const adapter = 'server/app/chickenbro/codex_adapter.py'
  assert.equal(delivery.qqbot[adapter], delivery.web[adapter])
  assert.equal(matrix.specializations.length, 33)
  assert.equal(matrix.profiles.completed + matrix.defaultTalents.completed + matrix.supplement.completed, 354)
  for (const group of [matrix.profiles, matrix.defaultTalents, matrix.supplement]) assert.equal(group.missingAfter, 0)
  const services = new Set()
  for (const [name, target] of Object.entries(receipt.targets)) {
    assert.equal(path.basename(target.backend), receipt.label)
    assert.equal(path.basename(target.retainedPrevious), previous.releaseDirectory)
    assert.equal(target.observed.samples, 11)
    assert.equal(target.observed.errorsSinceStart, 0)
    assert.ok(target.observed.durationSeconds >= 60 && target.observed.maxLatencyMs < 3000)
    assert.equal(target.observed.maxLatencyMs, Math.max(...target.observed.latencyMs))
    assert.ok(target.sameProcesses && target.noRestarts && target.emptyQueues && target.recovery.verified)
    assert.equal(target.recovery.migrations, 0)
    for (const key of ['errors', 'terminalInconsistent', 'restarts']) assert.equal(receipt.servicesRechecked[name][key], 0)
    for (const unit of target.services) services.add(unit)
  }
  assert.equal(services.size, state.delivery20261221Guidance.codex.verifiedProcesses)
  const { candidate, production, qqbot } = receipt.targets
  assert.ok(Date.parse(candidate.observed.observedAt) < Date.parse(production.activatedAt))
  assert.ok(Date.parse(production.observed.observedAt) < Date.parse(qqbot.activatedAt))
  for (const target of [candidate, production]) {
    assert.deepEqual(delivery[target.target], predecessor[target.target])
    assert.equal(path.basename(target.h5), previous.releaseDirectory + '-' + target.target)
    assert.ok(target.sessionsRevoked && target.secondOwnerDenied && target.previousHistory && target.csrfRejected && target.guestRejected)
    assert.equal(target.engineRevision, matrix.runtime)
    assert.equal(target.catalogRevision, matrix.revision)
    assert.deepEqual(target.simc.map(row => row.case), ['single', 'multi', 'talent'])
    assert.ok(target.simc.every(row => row.metric > 0 && row.config === 'verified' && row.localization === 'complete'))
    const historical = checks.historyReplay[target.target]
    assert.equal(target.history.reports.complete, target.history.validatedMetricsAndProvenance)
    assert.ok(target.history.reports.complete >= historical.reports.complete + 3)
    assert.ok(target.history.phaseReports >= historical.phaseReports)
    assert.equal(target.browser.length, 9)
    for (const width of [1440, 390, 844]) {
      const views = target.browser.filter(row => row.width === width)
      assert.deepEqual(views.map(row => row.case), ['single', 'multi', 'talent'])
      assert.ok(views.every(row => row.abilities > 0 && row.buffs > 0))
    }
    const turn = target.chat.at(-1)
    assert.equal(turn.status, 'succeeded')
    assert.equal(turn.event, 'completed')
    assert.equal(turn.revision, receipt.model.revision)
    assert.ok(turn.deltas > 0 && turn.tools.some(([tool, status]) => tool === 'simc.get' && status === 'completed'))
  }
  assert.equal(qqbot.approvedGroupCount, 2)
  assert.ok(qqbot.toolFreeGuidance && qqbot.queryOnly && qqbot.gatewayReady && !qqbot.testMessagesSent)
  assert.equal(qqbot.backend, surfaces.officialQqBot.cloudDirectory)
  assert.equal(qqbot.version, 'bounded-model-guidance-v3')
  for (const probe of [checks.guidance.stagedPackage, ...qqbot.guidance]) {
    assert.equal(probe.commands, 7)
    assert.equal(probe.commandModelCalls, 0)
    assert.deepEqual(probe.saturated, { outputs: 1, calls: 0, reason: 'busy' })
    assert.equal(probe.samples.length, 3)
    assert.ok(probe.samples.every(sample => sample.outputs === 1 && sample.calls <= 1 && sample.replySeconds <= 10.5))
  }
  assert.ok(qqbot.guidance.some(probe => probe.samples.some(sample => sample.delivered === 'model' && sample.calls === 1)))
  assert.equal(receipt.publicReadiness.status, 'ready')
  assert.equal(receipt.publicReadiness.stale, false)
  assert.ok(Object.values(receipt.publicReadiness.components).every(status => status === 'ready'))
  assert.equal(receipt.publicWebFilesMatched, Object.keys(delivery.production).length)
  assert.equal(receipt.publicEntryPointsMatched, 3)
  assert.equal(receipt.manualPostReleaseAcceptance, 'not_claimed')
})

function verifyEngineRelease(state, delivery, parent, latest) {
  const record = delivery.currentProduction
  const folder = path.dirname(record.evidence)
  const evidence = (name, digest) => {
    const bytes = fs.readFileSync(path.join(repositoryRoot, folder, name))
    assert.equal(createHash('sha256').update(bytes).digest('hex'), digest)
    return JSON.parse(bytes)
  }
  const receipt = evidence('release.json', record.receiptSha256)
  const files = evidence('delivery.json', record.deliveryPin)
  const web = delivery.web
  assert.equal(delivery.currentDelivery.evidence, record.evidence)
  assert.equal(receipt.toolsSha256, record.toolsSha256)
  assert.equal(receipt.deliveryPin, web.releaseId)
  assert.equal(web.releaseId, record.deliveryPin)
  assert.equal(files.sourceCommit, record.implementationCommit)
  assert.equal(receipt.sourceCommit, files.sourceCommit)
  assert.equal(web.previousReleaseId, parent.deliveryPin)
  assert.equal(files.parentDelivery, web.previousReleaseId)
  assert.equal(receipt.parentDelivery, files.parentDelivery)
  assert.equal(Object.keys(files.web).length, record.runtimeFilesMatched)
  const sim = delivery.simcRuntimeUpdate
  const pob = delivery.activeRuntime
  assert.equal(receipt.simcCommit, sim.engineSourceCommit)
  assert.equal(receipt.gameVersion, sim.gameBuild)
  assert.equal(files.simc.simc, sim.binarySha256)
  assert.equal(receipt.pob, pob.release)
  const versions = [pob.release, pob.previous, pob.legacy]
  if (pob.version026) versions.push(pob.version026)
  assert.equal(new Set(versions).size, delivery.currentDelivery.poe2.verifiedEngineCount)
  assert.ok(receipt.qqbotProcessesUnchanged)
  assert.ok(Date.parse(receipt.targets.candidate.observed.observedAt) < receipt.targets.production.activation * 1000)
  const previous = readJson('artifacts/verification/2026-12-18-game-review/release.json')
  const supplement = Object.fromEntries(Object.entries(record.verificationSha256)
    .map(([name, hash]) => [name, evidence(name, hash)]))
  assert.equal(supplement['checks.json'].sourceCommit, record.implementationCommit)
  if (latest) {
    assert.equal(versions.length, 4)
    assert.equal(supplement['checks.json'].simcCommit, sim.engineSourceCommit)
    const fire = supplement['fire.json']
    assert.deepEqual(fire.map(b => b.version), [pob.previous, pob.release])
    assert.deepEqual(fire.map(b => b.fireDamagePercent), [10, 12])
    assert.equal(fire[0].inputHash, fire[1].inputHash)
    assert.ok(fire[1].dps > fire[0].dps && fire[0].dps > 0)
  } else {
    assert.equal(versions.length, 3)
    assert.equal(supplement['catalogs.json'].commit, sim.engineSourceCommit)
  }
  assert.equal(supplement['art.json'].engineCommit, pob.release.split('@')[1])
  const quest = supplement['quest.json']
  assert.equal(quest.engine, pob.release)
  assert.deepEqual(quest.life, [1110, 1130, 1130])
  assert.ok(quest.atlas && quest.roundtrip && quest.passivePoints === 0)
  for (const key of ['candidate', 'production']) {
    const r = receipt.targets[key]
    assert.equal(r.verifiedAssets, Object.keys(files[key]).length)
    assert.equal(r.routeCount, 3)
    for (const version of versions) {
      const prefix = 'poe2-tree-art/' + version.split('@')[1].slice(0, 8) + '/'
      for (const name of ['icons.webp', 'manifest.json', 'NOTICE.txt']) assert.match(files[key][prefix + name], /^[0-9a-f]{64}$/)
    }
    assert.ok(r.history.byBuild[sim.gameBuild] >= 3 && r.history.byBuild[state.simcRuntimeUpdate20261218.gameBuild] > 0)
    assert.equal(r.history.reports.complete, r.history.validatedMetricsAndProvenance)
    assert.deepEqual(r.simc.map(j => j.case), ['single', 'multi', 'talent'])
    assert.ok(r.simc.every(j => j.build === sim.gameBuild && j.metric > 0 && j.config === 'verified' &&
      j.revision === 'simc:managed:' + sim.engineSourceCommit + ':' + sim.binarySha256 &&
      j.catalog === delivery.currentDelivery.simcReport.catalogRevision))
    assert.equal(new Set(r.simc.map(j => j.metric)).size, 3)
    assert.deepEqual(r.pob.map(b => b.engine), [pob.legacy, pob.release])
    assert.ok(r.pob.every(b => b.dps.baseline > 0 && b.dps.candidate > 0 && b.dps.delta !== 0))
    assert.ok(r.prior['1_0'].treeMatchesExport && r.prior['0_5'].treeMatchesExport && r.prior.simc.samePositiveMetric)
    for (const entry of previous[key].pob) {
      assert.equal(r.prior[entry.tree].priorJobHash, entry.jobHash)
      assert.equal(entry.engine, entry.tree === '1_0' ? (pob.version026 || pob.previous) : pob.legacy)
    }
    if (latest) {
      const yesterday = readJson(path.dirname(parent.evidence) + '/release.json').targets[key]
      assert.equal(r.previous.simc.priorJobHash, yesterday.simc[1].jobHash)
      assert.ok(r.previous.simc.samePositiveMetric)
      for (const b of yesterday.pob) {
        assert.equal(b.engine, b.tree === '1_0' ? pob.previous : pob.legacy)
        assert.equal(r.previous[b.tree].priorJobHash, b.jobHash)
        assert.ok(r.previous[b.tree].treeMatchesExport && r.previous[b.tree].secondOwnerDenied)
      }
    }
    assert.equal(r.browser.length, 6)
    for (const view of r.browser) {
      const build = r.pob.find(b => b.tree === view.tree)
      assert.equal(view.nodes, build.nodes)
      assert.equal(view.sets, build.weaponSets)
      assert.equal(view.overflow, false)
      if (view.tree === '1_0') assert.ok(view.exportChecked)
    }
    assert.ok(r.sameProcesses && r.noRestarts && r.emptyQueues && r.rollback.verified && !r.rollback.migrations)
    assert.ok(r.guestRejected && r.csrfRejected && r.sessionsRevoked && r.secondOwnerDenied)
    assert.ok(r.observed.samples >= 11 && r.observed.durationSeconds >= 60 && r.observed.maxLatencyMs < 3000)
    assert.equal(r.observed.errorsSinceStart, 0)
    for (const game of ['poe2', 'wow']) assert.ok(r.chat.some(c => c.game === game && c.status === 'succeeded' &&
      c.event === 'completed' && c.tools.some(([name, status]) => name === (game === 'wow' ? 'simc.get' : 'poe2.get') && status === 'completed')))
  }
  const external = supplement['public.json']
  assert.deepEqual(external.assets, files.production)
  assert.ok(!external.stale && external.ready.simc === 'ready' && external.ready.poe2 === 'ready')
  assert.equal(external.routes.length, 3)
  assert.ok(external.routes.every(r => r.hash === files.production['index.html']))
}

test('December 24 Web release binds SimC and three PoB revisions', () => {
  const state = readJson('docs/project-state.json')
  verifyEngineRelease(state, state.engines20261224, state.production20261221Maintenance, false)
})

test('December 25 engine update preserves all prior PoB engines and verifies SimC jobs', () => {
  const state = readJson('docs/project-state.json')
  verifyEngineRelease(state, {
    currentProduction: state.currentProduction, currentDelivery: state.currentDelivery,
    activeRuntime: state.poe2.activeRuntime, simcRuntimeUpdate: state.simcRuntimeUpdate,
    web: state.productSurfaces.web,
  }, state.engines20261224.currentProduction, true)
})

test('December 21 maintenance links the normalized units, retained Web files and isolated service checks', () => {
  const state = readJson('docs/project-state.json')
  const record = state.production20261221Maintenance
  const parent = state.production20261221Guidance
  const folder = path.dirname(record.evidence)
  const hash = data => createHash('sha256').update(data).digest('hex')
  function evidence(name, digest) {
    const bytes = fs.readFileSync(path.join(repositoryRoot, folder, name))
    assert.equal(hash(bytes), digest, name)
    return JSON.parse(bytes)
  }
  const receipt = evidence('release.json', record.receiptSha256)
  const current = evidence('delivery.json', record.deliveryPin)
  const checks = evidence('checks.json', receipt.preReleaseSha256)
  const before = readJson(path.dirname(parent.evidence) + '/delivery.json')
  assert.equal(record.evidence, state.delivery20261221Maintenance.evidence)
  assert.equal(record.evidence, state.qqOfficialBot.currentReleaseEvidence)
  assert.equal(record.directParent, 'production20261221Guidance')
  assert.equal(record.baseGit, receipt.pushedBeforeDeployment)
  assert.equal(record.implementationCommit, current.sourceCommit)
  assert.equal(receipt.sourceCommit, current.sourceCommit)
  assert.equal(receipt.sourceCommit, checks.sourceCommit)
  assert.equal(receipt.label, record.releaseDirectory)
  assert.equal(receipt.releasePin, record.manifestSha256)
  assert.equal(receipt.executor, checks.runner)
  const runbook = fs.readFileSync(path.join(repositoryRoot, 'docs/chickenbro-simc-production-runbook.md'), 'utf8')
  const [section] = runbook.split('## 上一版 Web 和当前官方渠道').slice(1)
  const commands = section.split('\n## ')[0].split('```bash\n')[1].split('```')[0]
  for (const binding of [
    'runner=' + receipt.executor,
    'pin=' + receipt.releasePin,
    'label=' + receipt.label,
    'echo "' + checks.runnerSha256 + '  $runner" | sudo sha256sum -c -',
  ]) assert.ok(commands.split('\n').includes(binding), binding)
  assert.equal(receipt.parentManifest, parent.manifestSha256)
  assert.equal(current.parentDelivery, parent.deliveryPin)
  assert.equal(receipt.parentDelivery, current.parentDelivery)
  assert.equal(receipt.deliveryPin, record.deliveryPin)
  assert.equal(record.deliveryPin, checks.deliverySha256)
  assert.equal(state.surfaces20261221Maintenance.web.releaseId, record.deliveryPin)
  assert.equal(state.surfaces20261221Maintenance.web.previousReleaseId, parent.deliveryPin)
  assert.equal(hash(JSON.stringify(receipt.toolSources)), checks.toolManifestSha256)
  for (const [file, sha] of Object.entries(receipt.toolSources)) {
    assert.equal(hash(fs.readFileSync(path.join(repositoryRoot, file))), sha, file)
  }
  for (const [tree, expected] of [['web', record.runtimeFilesMatched], ['qqbot', record.officialRuntimeFilesMatched]]) {
    assert.equal(Object.keys(current[tree]).length, expected)
    const removed = Object.keys(before[tree]).filter(p => !(p in current[tree]))
    assert.deepEqual(removed, tree === 'web' ? ['server/test_login_runtime.py'] : [])
    const changed = Object.keys(current[tree]).filter(p => current[tree][p] !== before[tree][p])
    assert.deepEqual(changed, tree === 'web'
      ? ['server/app/platform/config.py', 'server/poe2_candidate_runtime.py']
      : ['server/app/platform/config.py'])
  }
  assert.equal(checks.harness.afterFixtures, 0)
  assert.equal(checks.targetConfig.restoredAndCompared, checks.targetConfig.removed + checks.targetConfig.updated)
  assert.equal(checks.targetConfig.unchangedPids, true)
  assert.equal(receipt.controls.unexpectedDeletions, 0)
  assert.equal(receipt.manualPostReleaseAcceptance, 'not_claimed')
  assert.equal(receipt.publicReadiness.status, 'ready')
  assert.equal(receipt.publicReadiness.stale, false)
  assert.ok(Object.values(receipt.publicReadiness.components).every(v => v === 'ready'))
  assert.equal(receipt.publicWebFilesMatched, Object.keys(current.production).length)
  assert.equal(receipt.publicEntryPointsMatched, 3)
  for (const route of ['/test/', '/web-candidate/', '/api/v2-candidate/']) {
    assert.equal(receipt.publicRoutes[route], 410)
  }
  assert.equal(receipt.publicRoutes['/poe2-candidate/'], 404)
  const { candidate, production, qqbot } = receipt.targets
  assert.ok(Date.parse(candidate.observed.observedAt) < Date.parse(production.activatedAt))
  assert.ok(Date.parse(production.observed.observedAt) < Date.parse(qqbot.activatedAt))
  const services = new Set()
  for (const target of [candidate, production, qqbot]) {
    assert.equal(path.basename(target.backend), record.releaseDirectory)
    assert.equal(path.basename(target.retainedPrevious), parent.releaseDirectory)
    assert.ok(target.observed.samples >= 11 && target.observed.durationSeconds >= 60)
    assert.ok(target.observed.maxLatencyMs < 3000 && target.observed.errorsSinceStart === 0)
    assert.equal(target.observed.maxLatencyMs, Math.max(...target.observed.latencyMs))
    assert.ok(target.sameProcesses && target.noRestarts && target.emptyQueues && target.recovery.verified)
    assert.equal(target.recovery.migrations, 0)
    assert.equal(target.recovery.tables, checks.beforeSwitch[target.target].tables)
    for (const key of ['errors', 'terminalInconsistent', 'restarts']) {
      assert.equal(receipt.servicesRechecked[target.target][key], 0)
    }
    for (const unit of target.services) services.add(unit)
  }
  assert.equal(services.size, state.delivery20261221Maintenance.codex.verifiedProcesses)
  for (const target of [candidate, production]) {
    assert.deepEqual(current[target.target], before[target.target])
    assert.equal(path.basename(target.h5), record.retainedH5Parent + '-' + target.target)
    assert.ok(target.sessionsRevoked && target.secondOwnerDenied && target.previousHistory)
    assert.ok(target.csrfRejected && target.guestRejected)
    assert.deepEqual(target.simc.map(r => r.case), ['single', 'multi', 'talent'])
    assert.ok(target.simc.every(r => r.metric > 0 && r.localization === 'complete' && r.config === 'verified'))
    assert.equal(target.history.reports.complete, target.history.validatedMetricsAndProvenance)
    assert.equal(target.browser.length, 9)
    assert.ok(target.browser.every(v => v.abilities > 0 && v.buffs > 0))
    const turn = target.chat.at(-1)
    assert.ok(turn.status === 'succeeded' && turn.event === 'completed')
    assert.ok(turn.tools.some(([tool, status]) => tool === 'simc.get' && status === 'completed'))
    assert.equal(turn.revision, state.delivery20261221Maintenance.codex.runtimeRevision)
  }
  assert.equal(qqbot.backend, state.productSurfaces.officialQqBot.previousCloudDirectory)
  assert.equal(qqbot.approvedGroupCount, 2)
  assert.ok(qqbot.queryOnly && qqbot.toolFreeGuidance && qqbot.gatewayReady && !qqbot.testMessagesSent)
  assert.equal(qqbot.version, 'bounded-model-guidance-v3')
  assert.ok(qqbot.guidance.length && qqbot.guidance.every(p => p.commandModelCalls === 0 && p.commands === 7))
})

test('official service templates and recovery material match the isolated QQBot update', () => {
  const state = readJson('docs/project-state.json')
  const current = state.currentOfficialRelease
  const parent = state.production20261221Maintenance
  const surface = state.productSurfaces.officialQqBot
  const hash = bytes => createHash('sha256').update(bytes).digest('hex')
  const checked = (name, expected) => {
    const bytes = fs.readFileSync(path.join(repositoryRoot, name))
    assert.equal(hash(bytes), expected, name)
    return JSON.parse(bytes)
  }
  const receipt = checked(current.receipt, current.receiptSha256)
  const folder = path.dirname(current.receipt)
  const checks = checked(folder + '/checks.json', receipt.preReleaseSha256)
  const delivery = checked(surface.sourceEvidence, current.deliveryPin)
  const before = checked(path.dirname(parent.evidence) + '/delivery.json', parent.deliveryPin)
  assert.equal(parent.receiptSha256, receipt.parentReceiptSha256)
  assert.equal(parent.releaseDirectory, receipt.retainedWebRuntime)
  assert.equal(parent.manifestSha256, receipt.parentManifest)
  assert.equal(current.previousReleaseId, parent.deliveryPin)
  assert.equal(delivery.parentDelivery, parent.deliveryPin)
  assert.equal(current.baseGit, receipt.pushedBeforeDeployment)
  assert.equal(current.implementationCommit, delivery.sourceCommit)
  assert.equal(receipt.sourceCommit, checks.sourceCommit)
  assert.equal(receipt.sourceCommit, delivery.sourceCommit)
  assert.equal(receipt.releasePin, current.manifestSha256)
  assert.equal(receipt.deliveryPin, current.deliveryPin)
  assert.equal(checks.deliverySha256, current.deliveryPin)
  assert.equal(checks.guard, state.delivery20261221Maintenance.officialUnitGuard)
  assert.equal(hash(JSON.stringify(receipt.toolSources)), receipt.toolManifestSha256)
  assert.equal(receipt.toolManifestSha256, checks.toolManifestSha256)
  for (const [file, sha] of Object.entries(receipt.toolSources)) {
    assert.equal(hash(fs.readFileSync(path.join(repositoryRoot, file))), sha, file)
  }
  assert.deepEqual(Object.keys(delivery.qqbot), Object.keys(before.qqbot))
  const changed = Object.keys(delivery.qqbot).filter(file => delivery.qqbot[file] !== before.qqbot[file])
  assert.deepEqual(changed, checks.unitTemplates.map(name => 'server/qq-official/' + name).sort())
  assert.equal(changed.length, 2)
  for (const file of changed) {
    assert.equal(hash(fs.readFileSync(path.join(repositoryRoot, file))), delivery.qqbot[file], file)
  }
  assert.equal(receipt.activatedTemplatesMatched, 2)
  assert.equal(receipt.isolatedRestoredTemplates, 2)
  assert.equal(receipt.manualPostReleaseAcceptance, 'not_claimed')
  assert.equal(receipt.publicWebFilesMatched, Object.keys(before.production).length)
  assert.equal(receipt.publicEntryPointsMatched, 3)
  assert.equal(receipt.publicReadiness.status, 'ready')
  const bot = receipt.target
  assert.equal(path.basename(bot.backend), current.releaseDirectory)
  assert.equal(current.releaseDirectory, receipt.label)
  assert.equal(bot.backend, surface.cloudDirectory)
  assert.equal(bot.retainedPrevious, surface.previousCloudDirectory)
  assert.equal(path.basename(bot.retainedPrevious), parent.releaseDirectory)
  assert.equal(bot.approvedGroupCount, 2)
  assert.ok(bot.sameProcesses && bot.noRestarts && bot.emptyQueues && bot.recovery.verified)
  assert.equal(bot.recovery.migrations, 0)
  assert.ok(bot.observed.samples >= 11 && bot.observed.durationSeconds >= 60 && bot.observed.errorsSinceStart === 0)
  assert.ok(bot.gatewayReady && bot.queryOnly && bot.toolFreeGuidance && !bot.testMessagesSent)
  assert.equal(bot.version, state.delivery20261221Maintenance.officialGuidance.version)
  assert.ok(bot.guidance.length && bot.guidance.every(p => p.commands === 7 && p.commandModelCalls === 0 &&
    p.samples.length === 3 && p.samples.every(sample => sample.outputs === 1 && sample.replySeconds <= 10.5)))
  for (const key of ['production', 'candidate', 'qqbot']) {
    const status = receipt.servicesRechecked[key]
    assert.ok(status.unchangedProcesses && status.verifiedRecoveryPaths)
    assert.deepEqual([status.errors, status.terminalInconsistent, status.restarts], [0, 0, 0])
  }
  const guide = fs.readFileSync(path.join(repositoryRoot, 'docs/chickenbro-simc-production-runbook.md'), 'utf8')
  const [section] = guide.split('## 上一版 Web 和当前官方渠道').slice(1)
  const commands = section.split('\n## ')[0].split('```bash\n')[2].split('```')[0]
  for (const binding of [
    'runner=' + receipt.executor,
    'pin=' + receipt.releasePin,
    'label=' + receipt.label,
    'echo "' + receipt.executorSha256 + '  $runner" | sudo sha256sum -c -',
  ]) assert.ok(commands.split('\n').includes(binding), binding)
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

test('maintenance evidence reconciles restored archives with the Web and QQBot releases', () => {
  const state = readJson('docs/project-state.json')
  const record = state.delivery20261221Maintenance.maintenance
  const bytes = fs.readFileSync(path.join(repositoryRoot, record.cleanupEvidence))
  assert.equal(createHash('sha256').update(bytes).digest('hex'), record.cleanupSha256)
  const result = JSON.parse(bytes)
  assert.equal(result.webReceiptSha256, state.production20261221Maintenance.receiptSha256)
  assert.equal(result.officialReceiptSha256, state.currentOfficialRelease.receiptSha256)
  assert.equal(result.retentionReceiptSha256, state.jointRelease.privateCopyRetention.reconciliationSha256)
  const { cloud } = result
  const batches = Object.values(cloud.groups)
  assert.ok(batches.length > 0)
  assert.equal(batches.length, cloud.batches)
  assert.equal(cloud.allArchivesVerified, true)
  assert.equal(cloud.liveReferences, 0)
  assert.equal(cloud.originalLocationsPresent, 0)
  assert.equal(cloud.remainingHarnessFixtures, record.automationFixturesAfterRun)
  assert.equal(cloud.observedChangeBytes, cloud.finalFreeBytes - cloud.originalFreeBytes)
  for (const field of ['paths', 'entries', 'logicalBytes', 'archiveBytes']) {
    assert.equal(cloud.totals[field], batches.reduce((sum, batch) => sum + batch[field], 0), field)
  }
  for (const batch of batches) {
    assert.match(batch.planSha256, /^[a-f0-9]{64}$/)
    assert.match(batch.payloadSha256, /^[a-f0-9]{64}$/)
  }
  const guide = fs.readFileSync(path.join(repositoryRoot, state.delivery20261221Maintenance.evidence), 'utf8')
  assert.match(result.cloudReceiptSha256, /^[a-f0-9]{64}$/)
  assert.ok(guide.includes(result.cloudReceiptSha256))
})

test('the September retention check separates already-absent files from newly removed data', () => {
  const entry = readJson('docs/project-state.json').jointRelease.privateCopyRetention
  const bytes = fs.readFileSync(path.join(repositoryRoot, entry.lastReconciliation))
  assert.equal(createHash('sha256').update(bytes).digest('hex'), entry.reconciliationSha256)
  const receipt = JSON.parse(bytes)
  assert.equal(receipt.manifestSha256, entry.manifestSha256)
  assert.equal(receipt.status, entry.status)
  assert.equal(receipt.filesRemovedByThisCheck, 0)
  for (const scope of ['local', 'remote']) {
    const side = receipt[scope]
    assert.equal(side.inventorySha256, entry[scope + 'InventorySha256'])
    assert.equal(side.absentTargets + side.emptyTargets, side.targets)
    assert.equal(side.alreadyAbsent, side.registeredFiles)
  }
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
    'AGENTS.md',
    'README.md',
    'docs/badcase-evidence-contract.md',
    'docs/badcase-workflow-operations.md',
    'docs/development.md',
    'docs/test-account-login.md',
    'server/qq-official/README.md',
    'docs/user-guide.md',
    readJson('docs/project-state.json').currentProduction.evidence,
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

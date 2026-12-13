import assert from 'node:assert/strict'
import { spawn, type ChildProcess } from 'node:child_process'
import { createHash, randomUUID } from 'node:crypto'
import fs from 'node:fs'
import os from 'node:os'
import path from 'node:path'
import test from 'node:test'
import { fileURLToPath } from 'node:url'

import type { ManagedParticipantCommandOutcome } from '../../../packages/codex-thread-core/dist/index.js'
import { CalculationDeployment } from './participant-calculation-deployment.js'
import { CalculationRegistrationAttempt, ParticipantCalculations, calculationPlanDigest, calculationInlineCommand, calculationSavedBasis, hasUnverifiedLocalExit, isFailedCalculationWithoutReceipt, matchesFailedCalculationExit, parseCalculationPlan, verifyCalculationPlanSupport, verifyRetainedCompletedCalculation,
  type CalculationOwners, type CalculationPlan, type CalculationOriginal, type CalculationTarget, type CalculationDemonstrationWitness, type CalculationDisposition } from './participant-calculations.js'
import { ParticipantOperationCustody } from './participant-results.js'
import type { ParticipantPause } from './participant-control.js'
import type { ParticipantNativeExecution } from './participant-host.js'
import { createParticipantCalculationStop } from './participant-runtime.js'
import { participantRequestBindingMetadata, type ParticipantClosedNativeCustody, type ParticipantExecutionRecord, type ParticipantRecoveryReference } from './participant-state.js'
import { matchLostCalculationProof } from './participant-stopped-calculation.js'
import type { JsonObject } from './mission-bridge.js'
import { retainedCompletedFamily, stoppedPendingOutputFamily, verifyPeerNativeFiles } from './participant-stopped-family.js'
import { inspectCompletedFamilyRegistrations, inspectFailedRegistration, replayCompletedFamilyRegistrations, replayFailedRegistration } from './participant-stopped-recovery.js'
import { exerciseHeldMaintenanceReplay } from './participant-maintenance-replay.fixture.js'

const caller = { participantId: 'researcher-one', executionId: 'execution-original', nativeThreadId: 'thread-original' }

async function fixture(t: test.TestContext, calculationDirectory = 'custody', parent = os.tmpdir()) {
  const root = await fs.promises.mkdtemp(path.join(parent, 'rh-calculation-'))
  const workspace = path.join(root, 'workspace')
  await fs.promises.mkdir(workspace, { mode: 0o700 })
  const workspaces = new Map([[caller.executionId, workspace]])
  const source = path.join(workspace, 'calculation.cjs')
  const runToken = randomUUID()
  const plan: CalculationPlan = {
    calculationId: 'calculation-one', runToken, purpose: 'Preserve partial summation through supported interruption',
    command: 'node calculation.cjs ' + runToken, cwd: workspace,
    source: { reference: source, identity: 'source-one' }, parameters: { total: 100 }, inputs: [],
    progress: { reference: path.join(workspace, 'progress.log'), identity: runToken },
    stop: { action: 'interrupt' }, qualification: { sourceIdentity: 'source-one',
      evidence: [{ reference: 'staging-cooperative-fixture', identity: 'same-source-stop-and-resume' }],
      stoppingMechanism: 'Publish the completed batch, atomically publish terminal receipt and exit',
      resumptionMechanism: 'Validate source and parameters and continue saved next counter and accumulator',
      repeatedWorkBound: 'At most the current five-value batch', compatibility: 'Same source and total, immutable saved integer state' },
    stateReceiptPath: path.join(workspace, 'receipt.json'),
    resume: { owner: 'current responsible participant', instructions: 'Use the actual saved-state file with this exact source and parameters', needed: [] },
  }
  const target: CalculationTarget = { ...caller, turnId: 'turn-original', itemId: 'command-original', processId: 'process-original' }
  let matches: CalculationOriginal[] = []
  let complete = true
  let held = true
  let exited = false
  let descendants: 'settled' | 'unestablished' = 'settled'
  let exitCode: number | null = null
  let throwAfterControl = false
  let throwBeforeControl = false
  let custodyId = 'native-session-one'
  let registrationAllowed = true
  let stopCount = 0
  const effects = new Map<string, ManagedParticipantCommandOutcome>()
  const calls: string[] = []
  let onInterrupt: (() => void) | null = null
  const outcome = (operationId: string, controlApplied = false): ManagedParticipantCommandOutcome => ({
    executionId: caller.executionId, custodyId, operationId, state: 'completed', reason: null,
    result: { itemId: target.itemId, processId: target.processId, turnId: target.turnId,
      output: '', totalOutputBytes: 0, omittedOutputBytes: 0, outputScope: 'retained_head_tail_snapshot',
      exited, exitCode, controlApplied, descendantStatus: descendants, error: null, snapshotMode: controlApplied ? 'operation' : 'current',
      sourceCommandMatches: true },
  })
  const owners: CalculationOwners = {
    async authorizeRegistration(actual, action) {
      assert.ok(workspaces.has(actual.executionId))
      assert.equal(action, plan.stop.action)
      if (!registrationAllowed) throw new Error('current_control_not_authorized')
    },
    async readPlanSupport(_caller, actualPlan) {
      return { state: 'supported', planDigest: calculationPlanDigest(actualPlan), evidence: { owner: 'isolated test fixture admission' } }
    },
    workspaceRoot: actual => { const root = workspaces.get(actual.executionId); if (!root) throw new Error('unknown execution'); return root },
    async captureLaunchScope() { return { custodyId, afterCommandSequence: 0 } },
    async authorizeDelivery(actual, sourceExecutionId) {
      assert.ok(workspaces.has(actual.executionId) && workspaces.has(sourceExecutionId))
      if (!registrationAllowed) throw new Error('current_control_not_authorized')
    },
    async publishDelivery(actual, sourceExecutionId, publish) { await owners.authorizeDelivery(actual, sourceExecutionId); await publish() },
    async findOriginal(_caller, _plan, scope) { return { fresh: true, complete, matches: structuredClone(matches),
      ...(!matches.length && complete && held ? {heldInterval:{...scope,throughCommandSequence:scope.afterCommandSequence}} : {}) } },
    async admissionHeld() { return held },
    async publishRegistration(actual, action, publish) {
      await owners.authorizeRegistration(actual, action)
      assert.equal(held, true)
      await publish()
    },
    async control(actual, operation) {
      assert.deepEqual(actual, target)
      calls.push(operation.action)
      if (operation.action === 'readOperation') return effects.get(operation.operationId) ?? {
        executionId: caller.executionId, custodyId, operationId: operation.operationId, state: 'absent', reason: null, result: null,
      }
      if (operation.action === 'interrupt' || operation.action === 'write') {
        if (throwBeforeControl) throw new Error('request not dispatched')
        assert.equal(operation.custodyId, custodyId)
        stopCount += 1
        onInterrupt?.()
        const result = outcome(operation.operationId, true)
        effects.set(operation.operationId, result)
        if (throwAfterControl) throw new Error('lost native reply')
        return result
      }
      assert.equal(operation.action, 'poll')
      return outcome(operation.operationId)
    },
  }
  const options = { directory: path.join(root, calculationDirectory), missionId: 'rh', owners }
  const store = new ParticipantCalculations(options)
  async function receipt(disposition: 'saved' | 'completed' = 'saved', revision = 1, hashed = false) {
    const filename = path.join(workspace, 'state.json')
    await fs.promises.writeFile(filename, '{"next":10,"sum":45}', { mode: 0o600 })
    const stat = await fs.promises.stat(filename)
    await fs.promises.writeFile(plan.stateReceiptPath, JSON.stringify({
      schemaVersion: 'workstation_control.rh_calculation_state.v1', calculationId: plan.calculationId,
      runToken: plan.runToken, sourceIdentity: plan.source.identity, parameters: plan.parameters, inputs: plan.inputs,
      revision, disposition, exitCode: exitCode ?? 0, progress: { completed: 10, total: 100 },
      files: [{ path: filename, size: stat.size, identity: hashed
        ? 'sha256:' + createHash('sha256').update(await fs.promises.readFile(filename)).digest('hex') : 'saved-computation-one' }],
      continuation: disposition === 'saved' ? 'Continue from next=10 and sum=45' : null,
      resumedFrom: plan.resumeFrom ?? null,
      resumedMaterials: plan.resumeMaterials ?? null,
    }), { mode: 0o600 })
  }
  t.after(async () => { await fs.promises.rm(root, { recursive: true, force: true }) })
  return {
    root, workspace, source, plan, target, store, options, owners, calls, receipt,
    async addWorkspace(executionId: string) {
      const executionRoot = path.join(root, executionId)
      await fs.promises.mkdir(executionRoot, { mode: 0o700 }); workspaces.set(executionId, executionRoot)
      return { participantId: executionId, executionId, nativeThreadId: 'thread-' + executionId }
    },
    launch() { matches = [{ target, command: plan.command, cwd: plan.cwd, sourceCommandMatches: true }] },
    duplicate() { matches.push({ target: { ...target, itemId: 'second-command', processId: 'second-process' }, command: plan.command, cwd: plan.cwd,
      sourceCommandMatches: true }) },
    coverage(value: boolean) { complete = value }, hold(value: boolean) { held = value },
    finish(code = 0) { exited = true; exitCode = code }, descendants(value: typeof descendants) { descendants = value },
    loseReply(value: boolean) { throwAfterControl = value }, authorize(value: boolean) { registrationAllowed = value },
    loseBeforeDispatch(value: boolean) { throwBeforeControl = value }, nativeSession(value: string) { custodyId = value },
    interrupt(callback: () => void) { onInterrupt = callback }, stops: () => stopCount,
  }
}

function closedStop(f: Awaited<ReturnType<typeof fixture>>, finalCommandSequence: number | null,
  commands: ParticipantClosedNativeCustody['commands'] = []) {
  const closed: ParticipantClosedNativeCustody = { custodyId: 'native-session-one', executionId: caller.executionId, nativeThreadId: caller.nativeThreadId,
    closedAt: '2026-11-02T18:00:00Z', finalCommandSequence, commands }
  const execution = { ...caller, nativeCustodyId: closed.custodyId,
    closedNativeCustodies: { [closed.custodyId]: closed } } as ParticipantExecutionRecord
  const stop = createParticipantCalculationStop({ lookupExecution: () => execution, boundaryForExecution: () => null }, f.store)
  return { closed, execution, stop }
}

test('actual runtime closed-custody reconciliation requires an exact complete unlaunched interval', async t => {
  const f = await fixture(t)
  await f.store.register('register-original', caller, f.plan)
  f.hold(false)
  const c = closedStop(f, 0)
  assert.equal((await c.stop(caller.executionId, 'pause')).status, 'pending', 'missing native owner alone is not closed-custody proof')
  assert.equal((await c.stop(caller.executionId, 'pause', 'another-custody')).status, 'pending')
  const ready = await c.stop(caller.executionId, 'pause', c.closed.custodyId)
  assert.equal(ready.status, 'ready')
  assert.equal((ready.calculations as Array<{ state: string }>)[0]!.state, 'not_launched')
  c.closed.finalCommandSequence = 1
  assert.equal((await c.stop(caller.executionId, 'pause', c.closed.custodyId)).status, 'pending', 'unbound launch cannot disappear after a nonempty interval')
  c.closed.finalCommandSequence = null
  assert.equal((await c.stop(caller.executionId, 'pause', c.closed.custodyId)).status, 'pending', 'unknown legacy counters are not zero')
  const later = { ...c.closed, custodyId: 'later-session', finalCommandSequence: 0 }
  c.execution.nativeCustodyId = later.custodyId
  c.execution.closedNativeCustodies[later.custodyId] = later
  assert.equal((await c.stop(caller.executionId, 'pause', later.custodyId)).status, 'pending', 'a later empty Session cannot attest the earlier launch interval')
  assert.deepEqual(f.calls, [])
})

test('closed parent custody does not attest a helper calculation; both exact members must reconcile', async t => {
  const f = await fixture(t)
  const helper = { ...caller, nativeThreadId: 'internal-helper' }
  const helperRunToken = randomUUID()
  await f.store.register('register-root', caller, f.plan)
  await f.store.register('register-helper', helper, { ...f.plan, calculationId: 'helper-calculation', runToken: helperRunToken,
    command: f.plan.command.replace(f.plan.runToken, helperRunToken),
    stateReceiptPath: path.join(f.workspace, 'helper-receipt.json') })
  const c = closedStop(f, 0)
  assert.equal((await c.stop(caller.executionId, 'pause', c.closed.custodyId)).status, 'pending')
  const childClosed = { ...c.closed, nativeThreadId: helper.nativeThreadId }
  c.execution.nativeHelpers = { [helper.nativeThreadId]: { nativeThreadId: helper.nativeThreadId, parentThreadId: caller.nativeThreadId,
    nativeCustodyId: childClosed.custodyId, nativeCodeModeCollections: {}, closedNativeCustodies: { [childClosed.custodyId]: childClosed } } }
  const complete = await c.stop(caller.executionId, 'pause', c.closed.custodyId)
  assert.equal(complete.status, 'ready')
  assert.deepEqual((complete.calculations as Array<{ calculation_id: string; state: string }>).map(row => [row.calculation_id, row.state]),
    [['calculation-one', 'not_launched'], ['helper-calculation', 'not_launched']])
  childClosed.finalCommandSequence = 1
  assert.equal((await c.stop(caller.executionId, 'pause', c.closed.custodyId)).status, 'pending')
  assert.deepEqual(f.calls, [], 'closed reconciliation does not replay helper execution')
})

test('actual runtime preserves saved closed-custody work and rejects changed material without native replay', async t => {
  const f = await fixture(t)
  await f.store.register('register-original', caller, f.plan)
  f.launch(); f.finish(); await f.receipt()
  assert.equal((await f.store.stop(caller.executionId, f.plan.calculationId, 'original-pause')).state, 'stopped')
  const calls = [...f.calls]
  f.hold(false)
  const command: ParticipantClosedNativeCustody['commands'][number] = { itemId: f.target.itemId, turnId: f.target.turnId,
    processId: f.target.processId, status: 'completed', exitCode: 0, descendantStatus: 'settled' }
  const c = closedStop(f, 1, [command])
  const later = { ...c.closed, custodyId: 'later-session', finalCommandSequence: 0, commands: [] }
  c.execution.nativeCustodyId = later.custodyId
  c.execution.closedNativeCustodies[later.custodyId] = later
  const ready = await c.stop(caller.executionId, 'current-pause', later.custodyId)
  assert.equal(ready.status, 'ready', 'original command may belong to an earlier closed Session')
  assert.equal((ready.calculations as Array<{ disposition: string }>)[0]!.disposition, 'saved')
  c.closed.commands = [{ ...command, exitCode: 1 }]
  assert.equal((await c.stop(caller.executionId, 'current-pause', later.custodyId)).status, 'pending')
  c.closed.commands = [command]
  await fs.promises.appendFile(path.join(f.workspace, 'state.json'), 'changed')
  const historical = await c.stop(caller.executionId, 'current-pause', later.custodyId)
  assert.equal(historical.status, 'ready', 'the previously settled process does not block an unrelated pause')
  const [unavailable] = historical.calculations as unknown as CalculationDisposition[]
  assert.ok(unavailable)
  assert.equal(unavailable.state, 'historical_terminal')
  assert.equal(unavailable.disposition, 'unresolved')
  assert.equal(unavailable.reason, 'historical_terminal_material_unavailable')
  assert.equal(unavailable.materialIssue, 'calculation_saved_file_unavailable')
  assert.equal(unavailable.receipt, null)
  assert.deepEqual(unavailable.files, [], 'changed files cannot be returned as usable saved work')
  assert.deepEqual(f.calls, calls, 'reconciliation never polls, interrupts or resurrects a closed Session')
  assert.equal(f.stops(), 0)
})

test('a calculation reports only matching progress and keeps a settled failure separate from its result', async t => {
  const f = await fixture(t)
  const { plan, store } = f
  plan.progress.identity = 'workstation_control.rh_calculation_progress.v1'
  const inspect = async () => (await store.inspect(caller.executionId, plan.calculationId)).diagnostics!
  await store.requestLaunch('launch', caller, plan)
  assert.equal((await inspect()).progress.state, 'unavailable')
  f.launch()
  const progress = { schemaVersion: plan.progress.identity, calculationId: plan.calculationId, runToken: plan.runToken,
    sourceIdentity: plan.source.identity, unit: 'segments', completed: 60, total: 100, initialCompleted: 40, elapsedSeconds: 5 }
  const publish = (changes: JsonObject) => fs.promises.writeFile(plan.progress.reference, JSON.stringify({ ...progress, ...changes }))
  await publish({})
  const sample = await inspect()
  assert.equal(sample.execution.state, 'continuing')
  assert.equal(sample.progress.ratePerSecond, 4)
  assert.equal(sample.progress.estimatedRemainingSecondsAtSample, 10)
  assert.equal(sample.progress.runToken, undefined)
  assert.equal(typeof sample.storage.workspaceAvailableBytes, 'number')
  assert.deepEqual(sample.storage.physical, { state: 'unconfigured' })
  for (const changes of [{ calculationId: 'other' }, { runToken: 'prior' }, { sourceIdentity: 'new' }]) {
    await publish(changes)
    assert.deepEqual((await inspect()).progress, { state: 'binding_mismatch' })
  }
  for (const changes of [{ initialCompleted: 65 }, { total: 55 }, { total: 100.1 }, { elapsedSeconds: -1 },
    { unit: 'secret/path' }, { failureCode: 'private diagnostic text' }, { payload: 'private diagnostic text' }]) {
    await publish(changes)
    assert.deepEqual((await inspect()).progress, { state: 'invalid' })
  }
  await publish({ elapsedSeconds: 0 })
  assert.equal((await inspect()).progress.estimatedRemainingSecondsAtSample, null)
  await fs.promises.writeFile(plan.progress.reference, 'a'.repeat(65537))
  assert.deepEqual((await inspect()).progress, { state: 'invalid' })
  const external = path.join(f.root, 'outside')
  await fs.promises.rename(plan.progress.reference, external)
  await fs.promises.writeFile(external, JSON.stringify(progress))
  await fs.promises.symlink(external, plan.progress.reference)
  assert.deepEqual((await inspect()).progress, { state: 'invalid' })
  await fs.promises.unlink(plan.progress.reference)
  await publish({ failureCode: 'check_failed' })
  f.finish(1)
  f.descendants('unestablished')
  assert.equal((await inspect()).execution.nativeExit, 'unconfirmed')
  f.descendants('settled')
  const failure = await inspect()
  assert.equal(failure.execution.nativeExit, 'nonzero_without_verified_result')
  assert.equal(failure.execution.issue, 'receipt_absent')
  assert.equal(failure.execution.result, 'unresolved')
  assert.equal(failure.execution.exitCode, 1)
  assert.equal(failure.progress.failureCode, 'check_failed')
  assert.equal(failure.progress.estimatedRemainingSecondsAtSample, null)
  await fs.promises.writeFile(plan.stateReceiptPath, '{bad')
  assert.equal((await inspect()).execution.issue, 'invalid_receipt_json')
  assert.equal((await store.continuation(caller.executionId, plan.calculationId)).resume, null)
  assert.equal(f.stops(), 0)
})

test('shared physical headroom requires a fresh independently selected observation', async t => {
  const f = await fixture(t)
  const headroom = path.join(f.root, 'headroom.json')
  const deployment = new CalculationDeployment({ headroom }, process.getuid!())
  const store = new ParticipantCalculations({ ...f.options, deployment })
  const physical = async () => ((await store.capabilities(caller)).storage as JsonObject).physical as JsonObject
  const sample = { schemaVersion: 'workstation_control.rh_calculation_headroom.v1', sampledAt: new Date().toISOString(),
    physicalAvailableBytes: 12345, volume: '/example/research-data' }
  const publish = (changes: JsonObject) => fs.promises.writeFile(headroom, JSON.stringify({ ...sample, ...changes }), { mode: 0o600 })
  assert.equal((await physical()).state, 'unavailable')
  await publish({})
  assert.deepEqual(await physical(), { state: 'observed', sampledAt: sample.sampledAt, physicalAvailableBytes: 12345, volume: '/example/research-data' })
  for (const [delta, state] of [[-125_000, 'stale'], [60_000, 'future']] as const) {
    await publish({ sampledAt: new Date(Date.now() + delta).toISOString() })
    const result = await physical()
    assert.equal(result.state, state)
    assert.equal(result.physicalAvailableBytes, undefined)
  }
  for (const change of [{ volume: '/' }, { sampledAt: '2026-02-30T20:00:00Z' }, { physicalAvailableBytes: -1 }, { schemaVersion: 'v2' }]) {
    await publish(change)
    assert.deepEqual(await physical(), { state: 'invalid' })
  }
  await publish({})
  await fs.promises.chmod(headroom, 0o666)
  assert.deepEqual(await physical(), { state: 'invalid' })
})

test('sealed CPU package requires the selected release marker, full inventory, runtime and exact operation versions',
  { skip: process.platform !== 'linux' }, async t => {
    const temporary = await fs.promises.mkdtemp(path.join(os.tmpdir(), 'calculation-product-'))
    const revision = 'a'.repeat(40), release = path.join(temporary, revision)
    const native = path.join(release, 'native'), root = path.join(native, 'research-calculation')
    const sdk = path.join(native, 'research-sdk'), metadata = 'native/research-sdk/sdk.json'
    await fs.promises.mkdir(sdk, { recursive: true, mode: 0o700 })
    const lib = path.join(root, 'lib'), engineering = path.join(root, 'engineering')
    t.after(async () => {
      for (const directory of [release, native, root, sdk, lib, engineering]) {
        if (fs.existsSync(directory)) await fs.promises.chmod(directory, 0o700)
      }
      await fs.promises.rm(temporary, { recursive: true, force: true })
    })
    const deployment = new CalculationDeployment({ root, product: { rehearsal: false } }, process.getuid!())
    assert.deepEqual(await deployment.tools(), { state: 'unconfigured' })
    await fs.promises.mkdir(root, { recursive: true, mode: 0o700 })
    const hash = (value: string) => createHash('sha256').update(value).digest('hex')
    const record = { schema_version: 'wc.rh_mission_host_release.v1', release_sha: revision,
      service_package: '@workstation-control/rh-mission-host' }
    const python = await fs.promises.realpath('/usr/bin/python3')
    const operations = ['level90', 'eight', 'assess'].map(id => ({ id, backend: 'cpu', version: revision, description: id, entrypoint: 'calculate.py' }))
    const manifest = { schemaVersion: 'mathematical_research.calculation_package.v1', packageId: 'rh-calculations',
      sourceRevision: revision, gpuRelease: null, operations,
      runtime: [{ path: python, identity: 'sha256:' + await fileDigest(python) }],
      files: [{ path: 'calculate.py', identity: 'sha256:' + hash('program') },
        { path: 'lib/libfixture.so', identity: 'sha256:' + hash('numeric') },
        { path: 'engineering/README.md', identity: 'sha256:' + hash('private programs') }] }
    const member = async (name: string, text: string, mode = 0o444) => {
      const file = path.join(release, name)
      if (fs.existsSync(file)) await fs.promises.chmod(file, 0o600)
      await fs.promises.writeFile(file, text, { mode: 0o600 })
      await fs.promises.chmod(file, mode)
      return { path: name, mode, type: 'file', bytes: Buffer.byteLength(text), sha256: hash(text) }
    }
    const program = 'native/research-calculation/calculate.py'
    for (const directory of [lib, engineering]) await fs.promises.mkdir(directory, { mode: 0o700 })
    const numeric = await member('native/research-calculation/lib/libfixture.so', 'numeric')
    const guide = await member('native/research-calculation/engineering/README.md', 'private programs')
    for (const directory of [lib, engineering]) await fs.promises.chmod(directory, 0o555)
    // The release metadata exceeds the package file limit and one ordinary
    // read buffer. Projecting it must not truncate or relax package checks.
    const unrelated = Array.from({ length: 2400 }, (_, i) =>
      ({ path: 'rest/' + i, type: 'file', mode: 0o444, bytes: 0, sha256: hash('') }))
    const install = async (changes: JsonObject = {}, marker: JsonObject = {}, includeProgram = true, sdkText?: string) => {
      const entries = [...unrelated, numeric, guide,
        await member('.vector-mosaic-rh-mission-release.json', JSON.stringify({ ...record, ...marker })),
        await member('native/research-calculation/manifest.json', JSON.stringify({ ...manifest, ...changes }))]
      if (includeProgram) entries.push(await member(program, 'program', 0o555))
      if (sdkText !== undefined) entries.push(await member(metadata, sdkText))
      await member('built-artifact.json', JSON.stringify({ schema_version: 'wc.rh_mission_built_installation.v1',
        manifest: { schema_version: 'wc.rh_mission_built_artifact.v1', release_sha: revision, entries } }))
    }
    await install()
    for (const directory of [release, native, root]) await fs.promises.chmod(directory, 0o555)
    const tools = await deployment.tools()
    assert.equal(tools.state, 'installed')
    const pin = { packageId: manifest.packageId, identity: 'sha256:' + hash(JSON.stringify(manifest)) }
    assert.deepEqual(tools.calculationPackage, pin)
    assert.deepEqual(tools.operations, operations.map(row => ({ ...row, entrypoint: path.join(release, program) })))
    assert.deepEqual(tools.engineering, { guide: path.join(release, guide.path), nativeSdk: null })
    await deployment.checkPackage({ calculationPackage: pin })
    for (const value of [pin.identity, null, { ...pin, root }, { ...pin, identity: 'bad' }]) {
      await assert.rejects(deployment.checkPackage({ calculationPackage: value }), /calculation_package_pin_invalid/)
    }
    await member(program, 'changed', 0o555)
    await assert.rejects(deployment.checkPackage({ calculationPackage: pin }), /calculation_package_unavailable/)
    await install({}, {}, false)
    assert.deepEqual(await deployment.tools(), { state: 'invalid' })
    await install({}, { release_sha: 'b'.repeat(40) })
    assert.deepEqual(await deployment.tools(), { state: 'invalid' })
    for (const change of [{ sourceRevision: 'b'.repeat(40) }, { gpuRelease: 'c'.repeat(64) },
      { operations: operations.map(row => ({ ...row, version: 'old' })) },
      { operations: [...operations, { ...operations[0], id: 'moments128', backend: 'gpu' }] },
      { runtime: [{ path: python, identity: 'sha256:' + hash('other') }] }]) {
      await install(change)
      assert.deepEqual(await deployment.tools(), { state: 'invalid' })
    }
    // The Host selects a companion only through the immutable product and
    // matching package. The staging SDK verifier checks the toolchain tree.
    const external = '/usr/lib/x86_64-linux-gnu/libmvec.so.1'
    const runtime = { [external]: 'sha256:' + await fileDigest(external) }
    const numerical = { 'libfixture.so': 'sha256:' + numeric.sha256 }
    const descriptor = JSON.stringify({ target: 'fixture', runtime, numerical })
    const paired = { nativeSdk: 'sha256:' + hash(descriptor) }
    await install(paired)
    assert.deepEqual(await deployment.tools(), { state: 'invalid' })
    await install({}, {}, true, descriptor)
    await fs.promises.chmod(sdk, 0o555)
    assert.deepEqual(await deployment.tools(), { state: 'invalid' })
    for (const mismatch of [{ runtime: { [external]: 'sha256:' + hash('different') }, numerical },
      { runtime, numerical: { 'libfixture.so': 'sha256:' + hash('wrong') } },
      { runtime: { ['/tmp/foreign']: runtime[external] }, numerical }, { runtime, numerical: {} }]) {
      const data = JSON.stringify(mismatch)
      await install({ nativeSdk: 'sha256:' + hash(data) }, {}, true, data)
      assert.deepEqual(await deployment.tools(), { state: 'invalid' })
    }
    await install(paired, {}, true, descriptor)
    const configured = await deployment.tools()
    assert.equal(configured.state, 'installed')
    assert.deepEqual(configured.engineering, { guide: path.join(release, guide.path), nativeSdk: paired.nativeSdk })
    await member(metadata, descriptor.replace('fixture', 'changed'))
    assert.deepEqual(await deployment.tools(), { state: 'invalid' })
    await install(paired, {}, true, '{}')
    assert.deepEqual(await deployment.tools(), { state: 'invalid' })
    await install()
    await deployment.checkPackage({ calculationPackage: pin })
    await fs.promises.chmod(root, 0o755)
    assert.deepEqual(await deployment.tools(), { state: 'invalid' })
  })

test('a broken optional package preserves old work and permits new unpinned workspace calculations', async t => {
  const f = await fixture(t)
  await f.store.requestLaunch('original', caller, f.plan)
  f.launch()
  f.finish()
  await f.receipt('completed')
  const original = await f.store.readCurrent(caller.executionId, f.plan.calculationId)
  assert.equal(original?.observation?.disposition, 'completed')
  const root = path.join(f.root, 'native', 'research-calculation')
  await fs.promises.mkdir(root, { recursive: true, mode: 0o700 })
  const deployment = new CalculationDeployment({ root, product: { rehearsal: false } }, process.getuid!())
  const reopened = new ParticipantCalculations({ ...f.options, deployment })
  assert.deepEqual((await reopened.capabilities(caller)).calculationTools, { state: 'invalid' })
  assert.deepEqual(await reopened.readCurrent(caller.executionId, f.plan.calculationId), original)
  const repeated = await reopened.requestLaunch('again', caller, f.plan)
  assert.equal(repeated.status, 'existing_launch')
  assert.equal(repeated.managed_calculation_launch, undefined)
  assert.equal((await reopened.continuation(caller.executionId, f.plan.calculationId)).state, 'completed')
  const fresh = await fixture(t)
  const store = new ParticipantCalculations({ ...fresh.options, deployment })
  assert.equal((await store.requestLaunch('fresh', caller, fresh.plan)).status, 'launch_requested')
})

test('manifest identities cover entrypoint and dependencies on admission and retry while original results survive upgrades', async t => {
  const f = await fixture(t)
  const root = path.join(f.root, 'release')
  await fs.promises.mkdir(root, { mode: 0o755 })
  const deployment = new CalculationDeployment({ root }, process.getuid!())
  const store = new ParticipantCalculations({ ...f.options, deployment })
  const manifest = path.join(root, 'manifest.json'), dependency = path.join(root, 'table.bin')
  const identity = (data: string) => 'sha256:' + createHash('sha256').update(data).digest('hex')
  const contents = 'input'.repeat(70000)
  await fs.promises.writeFile(path.join(root, 'run'), 'program', { mode: 0o555 })
  await fs.promises.writeFile(dependency, contents, { mode: 0o600 })
  const operation = { id: 'sum', version: '1', description: 'Integer sum', backend: 'cpu', entrypoint: 'run' }
  const files = [{ path: 'run', identity: identity('program') }, { path: 'table.bin', identity: identity(contents) }]
  const data = { schemaVersion: 'mathematical_research.calculation_package.v1', packageId: 'stage-1', files, operations: [operation] }
  const publish = (change: JsonObject) => fs.promises.writeFile(manifest, JSON.stringify({ ...data, ...change }), { mode: 0o600 })
  for (const change of [{ files: [files[0], files[0]] }, { files: [files[1]] }, { operations: [operation, operation] },
    { runtime: [] }, { runtime: [{ ...files[0], path: dependency }] },
    { runtime: [{ path: '/usr/bin/python3.12', identity: identity('changed') }] },
    { operations: [{ ...operation, entrypoint: '../run' }] }, { files: [...files, { ...files[0], path: './run' }] }]) {
    await publish(change)
    assert.deepEqual(await deployment.tools(), { state: 'invalid' })
  }
  await publish({})
  const calculationPackage = { packageId: data.packageId, identity: identity(JSON.stringify(data)) }
  assert.deepEqual((await store.capabilities(caller)).calculationTools, { state: 'installed', calculationPackage,
    operations: [{ ...operation, entrypoint: path.join(root, 'run') }] })
  f.plan.parameters = { calculationPackage }
  await assert.rejects(f.store.requestLaunch('missing', caller, f.plan), /calculation_package_unavailable/)
  await assert.rejects(store.requestLaunch('wrong', caller, { ...f.plan,
    parameters: { calculationPackage: { ...calculationPackage, identity: identity('other') } } }), /calculation_package_changed/)
  assert.equal(await store.read(caller.executionId, f.plan.calculationId), null)
  assert.equal((await store.requestLaunch('one', caller, f.plan)).status, 'launch_requested')
  f.owners.canRetryUnlaunched = async () => true
  await fs.promises.writeFile(dependency, contents.slice(1) + 'x')
  await assert.rejects(store.requestLaunch('retry', caller, f.plan), /calculation_package_unavailable/)
  f.launch()
  f.finish(0)
  await f.receipt('completed')
  assert.equal((await store.requestLaunch('recover', caller, f.plan)).status, 'existing_launch')
  assert.equal((await store.inspect(caller.executionId, f.plan.calculationId)).diagnostics!.execution.result, 'completed')
  await fs.promises.unlink(dependency)
  await fs.promises.writeFile(path.join(f.root, 'outside'), contents)
  await fs.promises.symlink(path.join(f.root, 'outside'), dependency)
  assert.deepEqual(await deployment.tools(), { state: 'invalid' })
})

test('prelaunch custody is attributed and cannot be registered after launch or silently rebound', async t => {
  const f = await fixture(t)
  f.authorize(false)
  await assert.rejects(f.store.register('register-one', caller, f.plan), /not_authorized/)
  assert.equal(await f.store.read(caller.executionId, f.plan.calculationId), null)
  f.authorize(true)
  const registered = await f.store.register('register-one', caller, f.plan)
  assert.equal(registered.target, null)
  f.launch()
  assert.deepEqual(await f.store.register('register-one', caller, f.plan), registered)
  await assert.rejects(f.store.register('register-one', caller, { ...f.plan, stop: { action: 'write', chars: 'stop\n' } }), /registration_reused/)
  f.duplicate()
  const blocked = await f.store.stop(caller.executionId, f.plan.calculationId, 'maintenance-one')
  assert.equal(blocked.reason, 'original_launch_ambiguous')
  assert.equal(f.stops(), 0)
})

test('unregistered, unheld and incomplete native coverage remain pending without a stop', async t => {
  const f = await fixture(t)
  assert.equal((await f.store.stop(caller.executionId, 'missing', 'pause')).reason, 'calculation_not_registered')
  await f.store.register('register-one', caller, f.plan)
  f.launch()
  f.hold(false)
  assert.equal((await f.store.stop(caller.executionId, f.plan.calculationId, 'pause')).reason, 'native_admission_not_held')
  f.hold(true)
  f.coverage(false)
  assert.equal((await f.store.stop(caller.executionId, f.plan.calculationId, 'pause')).reason, 'original_command_coverage_incomplete')
  assert.equal(f.stops(), 0)
})

test('unverified source/support remains attributed custody and never licenses a supposedly safe stop', async t => {
  const f = await fixture(t)
  f.owners.readPlanSupport = async (_actor, plan) => ({ state: 'unverified', planDigest: calculationPlanDigest(plan), evidence: { reason: 'mutable source is not launch-bound' } })
  const registered = await f.store.register('register-one', caller, f.plan)
  assert.equal(registered.admission.state, 'unverified')
  f.launch()
  assert.equal((await f.store.stop(caller.executionId, f.plan.calculationId, 'pause')).reason, 'calculation_source_or_stopping_support_unverified')
  assert.equal(f.stops(), 0)
  assert.equal((await f.store.protectedMaterials(caller.executionId)).length, 1)
  f.finish()
  f.nativeSession('other-session')
  await assert.rejects(f.store.stop(caller.executionId, f.plan.calculationId, 'pause'), /native_outcome_binding_changed/)
  f.nativeSession('native-session-one')
  await f.receipt('saved', 1, true)
  assert.equal((await f.store.stop(caller.executionId, f.plan.calculationId, 'pause')).reason, 'calculation_completion_receipt_required')
  await f.receipt('completed', 1, true)
  f.descendants('unestablished')
  assert.equal((await f.store.stop(caller.executionId, f.plan.calculationId, 'pause')).reason, 'calculation_tree_unestablished')
  f.descendants('settled')
  assert.equal((await f.store.stop(caller.executionId, f.plan.calculationId, 'pause')).disposition, 'completed')
  assert.ok(f.calls.every(action => action === 'poll'))
})

test('an exact closed command can establish prior completion without a new native poll or a stop demonstration', async t => {
  const f = await fixture(t)
  f.owners.readPlanSupport = async (_actor, plan) => ({ state: 'unverified', planDigest: calculationPlanDigest(plan), evidence: {} })
  await f.store.register('register', caller, f.plan)
  f.launch()
  await f.store.stop(caller.executionId, f.plan.calculationId, 'initial-pause')
  const calls = [...f.calls]
  const command: ParticipantClosedNativeCustody['commands'][number] = { itemId: f.target.itemId, turnId: f.target.turnId,
    processId: f.target.processId, status: 'completed', exitCode: 0, descendantStatus: 'settled' }
  const c = closedStop(f, 1, [command])
  await f.receipt('completed', 1, true)
  const inspection = { directory: f.options.directory, missionId: f.options.missionId, executionId: caller.executionId,
    participantId: caller.participantId, workspaceRoot: f.workspace, calculationId: f.plan.calculationId, closed: c.closed }
  const before = await f.store.read(caller.executionId, f.plan.calculationId)
  assert.equal((await ParticipantCalculations.inspectClosedCompletion(inspection)).disposition, 'completed')
  assert.deepEqual(await f.store.read(caller.executionId, f.plan.calculationId), before, 'stopped inspection cannot publish or dispatch')
  assert.equal((await ParticipantCalculations.inspectClosedCompletion({ ...inspection, workspaceRoot: f.root })).state, 'pending')
  assert.equal((await ParticipantCalculations.inspectClosedCompletion({ ...inspection,
    closed: { ...c.closed, custodyId: 'other-session' } })).state, 'pending')
  const stop = () => c.stop(caller.executionId, 'current-pause', c.closed.custodyId)
  for (const wrong of [{ ...command, turnId: 'other-turn' }, { ...command, processId: 'other-process' },
    { ...command, descendantStatus: 'unestablished' as const }, { ...command, exitCode: 1 }]) {
    c.closed.commands = [wrong]
    assert.equal((await stop()).status, 'pending')
  }
  c.closed.commands = [command]
  await fs.promises.writeFile(path.join(f.workspace, 'state.json'), '{"next":10,"sum":46}')
  assert.equal((await stop()).status, 'pending', 'same-length substitution before first acceptance must fail')
  await f.receipt('completed', 1, true)
  assert.equal((await stop()).status, 'ready')
  const recorded = await f.store.read(caller.executionId, f.plan.calculationId)
  assert.equal(recorded?.stop, null)
  assert.equal(recorded?.observation?.nativeOutcome, null)
  assert.equal(recorded?.observation?.settlement?.custodyId, c.closed.custodyId)
  assert.equal((await stop()).status, 'ready', 'a second check reads the originally pinned files')
  await fs.promises.writeFile(path.join(f.workspace, 'state.json'), '{"next":10,"sum":46}')
  assert.equal((await stop()).status, 'pending', 'same-size changed material invalidates replay')
  assert.deepEqual(f.calls, calls)
})

async function completedRegistrationPair(f: Awaited<ReturnType<typeof fixture>>) {
  f.owners.readPlanSupport = async (_actor, plan) => ({ state:'unverified', planDigest:calculationPlanDigest(plan),
    evidence:{reason:'actual_demonstration_original_unavailable'} })
  await f.store.register('register', caller, f.plan)
  f.launch()
  f.finish()
  await f.receipt('completed', 1, true)
  assert.equal((await f.store.stop(caller.executionId, f.plan.calculationId, 'original-hold')).reason, 'terminal_workload_state_retained')
  const runToken = randomUUID()
  const sibling = {...f.plan,calculationId:'unlaunched-sibling',runToken,command:f.plan.command.replace(f.plan.runToken,runToken),
    stateReceiptPath:path.join(f.workspace,'unlaunched-receipt.json')}
  const find = f.owners.findOriginal
  let heldCut = false
  f.owners.findOriginal = async (actor, plan, scope) => {
    if (plan.calculationId !== sibling.calculationId) return find(actor,plan,scope)
    const next = {custodyId:scope.custodyId,afterCommandSequence:1}
    return {fresh:true,complete:true,matches:[],...(heldCut ? {heldInterval:{...scope,throughCommandSequence:1},
      scopeUpdate:{scope:next,evidence:{kind:'held_complete_native_interval_without_launch',custody_id:scope.custodyId,through_command_sequence:1}}} : {})}
  }
  await f.store.register('register-sibling',caller,sibling)
  const holdSibling = () => f.store.stop(caller.executionId,sibling.calculationId,'original-hold')
  assert.equal((await holdSibling()).state,'pending','an unheld lookup cannot publish an empty launch interval')
  heldCut = true
  const firstHold = await holdSibling()
  assert.deepEqual(firstHold.heldInterval,{custodyId:'native-session-one',afterCommandSequence:0,throughCommandSequence:1})
  assert.deepEqual((await holdSibling()).heldInterval,{custodyId:'native-session-one',afterCommandSequence:1,throughCommandSequence:1})
  const records = await ParticipantCalculations.listStoppedForExecution(f.options.directory, f.options.missionId, caller.executionId)
  assert.equal(records.length, 2)
  const record = records.find(r=>r.plan.calculationId===f.plan.calculationId)!
  const unlaunched = records.find(r=>r.plan.calculationId===sibling.calculationId)!
  assert.equal(record.stop, null)
  assert.equal(record.admission.state, 'unverified')
  const command = {itemId:f.target.itemId, turnId:f.target.turnId, processId:f.target.processId,
    status:'completed', exitCode:0, descendantStatus:'settled'} as const
  const observedAt = new Date().toISOString()
  const native = {threadId:caller.nativeThreadId,executionId:caller.executionId,mode:'goal',freshness:'fresh',observedAt,
    lifecycle:'suspended',goalStatus:'complete',activeTurnId:null,threadStatus:{type:'idle'},latestTurn:{id:f.target.turnId,status:'completed'},
    pendingOwnerOperations:0,readErrors:[],uncertainInputs:[],commandCoverage:'connection_lifetime',commands:[command],internalHelpers:[],
    control:{executionId:caller.executionId,custodyId:record.launchScope.custodyId,held:true,helpersCoverage:'current_family_incarnation',
      helperGeneration:0,helperMembers:[],admittedToolCalls:[],unresolvedCodeModeExecutions:[],admittedTools:0,activeInference:0,
      activeOwnerOperations:0,blockedTools:0,waitingInference:0,familyAdmittedTools:0,familyActiveInference:0,familyActiveOwnerOperations:0,
      familyWaitingInference:0,commandSequence:1}}
  return { sibling, record, unlaunched, records, command, native, observedAt }
}

test('installed held maintenance preserves a mixed completed calculation family and the original unsubmitted assignment through process closure', {
  skip: process.env.RH_STAGING_HELD_REPLAY !== '1' && 'uses an isolated, root-owned staging service and installed native executable',
}, async t => {
  assert.equal(os.hostname(), 'staging.example.invalid')
  assert.equal(process.geteuid?.(), 0)
  const f = await fixture(t, 'participant-calculations', '/tmp')
  const pair = await completedRegistrationPair(f)
  await exerciseHeldMaintenanceReplay({ root: f.root, missionId: f.options.missionId, researcher: caller, workspace: f.workspace,
    native: pair.native, records: pair.records })
  assert.deepEqual(await f.store.read(caller.executionId, f.plan.calculationId), pair.record)
  assert.deepEqual(await f.store.read(caller.executionId, pair.sibling.calculationId), pair.unlaunched)
  assert.deepEqual(f.calls, ['poll'])
})

test('a completed Goal retains separate completed and unlaunched calculations across shutdown and cold replay', async t => {
  const f = await fixture(t)
  const { sibling, record, unlaunched, records, command, native, observedAt } = await completedRegistrationPair(f)
  const execution = {...caller,nativeCustodyId:record.launchScope.custodyId,role:'researcher',workspaceRoot:f.workspace,
    phase:'suspending',lastNativeState:native,nativeHelpers:{},nativeCodeModeCollections:{},closedNativeCustodies:{},
    request:{mode:'goal',developerInstructions:'Research the assigned question.'}} as unknown as ParticipantExecutionRecord
  const held = {...execution,phase:'completed',lastNativeState:structuredClone(native),native_helpers:[],pending_native_output_collections:[],
    requestBindingMetadata:participantRequestBindingMetadata(execution.request)}
  const rollout = path.join(f.workspace, 'rollout-original-' + caller.nativeThreadId + '.jsonl')
  await fs.promises.writeFile(rollout,'retained original')
  const stat = await fs.promises.stat(rollout)
  const before = {observed_at:observedAt,unit:{MainPID:'17',ActiveState:'deactivating'},processes:[{pid:19,ppid:17,start_ticks:190,
    workspace_root:f.workspace,canonical_fds:[{fd:3,path:rollout,device:stat.dev,inode:stat.ino,bytes:stat.size}]}]}
  const after = {observed_at:observedAt,processes:[]}
  const receipt = {basis:'verified_service_cgroup_closure',observed_at:observedAt,evidence_sha256:'1'.repeat(64)}
  assert.equal(retainedCompletedFamily(execution,held), true)
  const family = stoppedPendingOutputFamily(execution,held,before,after,'original-hold',receipt,'shutdown',[])
  assert.equal(family.proof.basis, 'completed_original_goal')
  await verifyPeerNativeFiles(family.proof)
  const closures = [family.closed,...family.helpers]
  const inspect = () => inspectCompletedFamilyRegistrations(f.options.directory,f.options.missionId,execution,closures,records)
  const checks = await inspect()
  const replay = () => replayCompletedFamilyRegistrations(f.options.missionId,execution,closures,checks)
  const completedCheck = checks.find(c=>c.calculation_id===f.plan.calculationId)!
  const unlaunchedCheck = checks.find(c=>c.calculation_id===sibling.calculationId)!
  assert.ok('completed_registration' in completedCheck)
  assert.ok('unlaunched_registration' in unlaunchedCheck)
  assert.deepEqual(completedCheck.completed_registration, record)
  assert.deepEqual(unlaunchedCheck.unlaunched_registration, unlaunched)
  assert.equal(Object.hasOwn(completedCheck, 'report_sha256'), false)
  replay()
  assert.deepEqual(await f.store.read(caller.executionId, f.plan.calculationId), record)
  assert.deepEqual(f.calls, ['poll'])

  const wrongFrontier = {...family.closed,finalCommandSequence:record.launchScope.afterCommandSequence}
  const unresolvedCommand = {...command,descendantStatus:'unestablished'} as const
  for (const wrong of [wrongFrontier, {...family.closed,custodyId:'other'}, {...family.closed,commands:[unresolvedCommand]},
    {...family.closed,commands:[command,command]}, {...family.closed,commands:[{...command,exitCode:1}]}]) {
    assert.throws(()=>verifyRetainedCompletedCalculation(record,wrong), /original_command_unconfirmed/)
  }
  const observation = record.observation!, original = observation.nativeOutcome!
  const changed = {...record,observation:{...observation,nativeOutcome:{...original,result:{...original.result!,sourceCommandMatches:false}}}}
  assert.throws(()=>verifyRetainedCompletedCalculation(changed,family.closed), /original_completion_unconfirmed/)
  const partial = {...record,retainedTerminal:null}
  assert.throws(()=>verifyRetainedCompletedCalculation(partial,family.closed), /original_completion_unconfirmed/)
  const forged = structuredClone(completedCheck)
  forged.completed_registration.registrationOperationId = 'other'
  assert.throws(()=>replayCompletedFamilyRegistrations(f.options.missionId,execution,closures,[forged,unlaunchedCheck]), /original_changed/)
  const legacyRegistration = structuredClone(unlaunched)
  delete legacyRegistration.observation!.heldInterval // Earlier Host releases retained the scope and its transitions separately.
  const [legacy] = await inspectCompletedFamilyRegistrations(f.options.directory,f.options.missionId,execution,closures,[legacyRegistration])
  replayCompletedFamilyRegistrations(f.options.missionId,execution,closures,[legacy!])
  assert.throws(()=>replayCompletedFamilyRegistrations(f.options.missionId,execution,closures,
    [{...unlaunchedCheck,unlaunched_registration:undefined,completed_registration:unlaunched}]), /original_changed/)
  for (const finalCommandSequence of [null, 0, 2]) {
    await assert.rejects(inspectCompletedFamilyRegistrations(f.options.directory,f.options.missionId,execution,
      [{...family.closed,finalCommandSequence}],[legacyRegistration]), /unlaunched_calculation_original_changed/)
  }

  const raw = await fs.promises.readFile(f.plan.stateReceiptPath)
  await fs.promises.writeFile(f.plan.stateReceiptPath,JSON.stringify({...record.retainedTerminal!.receipt,revision:2}))
  await assert.rejects(inspect,/terminal_receipt_changed/)
  await fs.promises.writeFile(f.plan.stateReceiptPath,raw)
  await fs.promises.writeFile(record.retainedTerminal!.files[0]!.path,'{"next":10,"sum":46}')
  await assert.rejects(inspect,/saved_material_changed/)
  replay()
  assert.deepEqual(f.calls, ['poll'])
})

test('an uncertain stop retains original action and restart reconciles without duplicate input', async t => {
  const f = await fixture(t)
  await f.store.register('register-one', caller, f.plan)
  f.launch()
  f.loseReply(true)
  await assert.rejects(f.store.stop(caller.executionId, f.plan.calculationId, 'pause'), /lost native reply/)
  const persisted = await f.store.read(caller.executionId, f.plan.calculationId)
  assert.equal(persisted?.stop?.attempted, true)
  f.loseReply(false)
  const recovered = new ParticipantCalculations(f.options)
  assert.equal((await recovered.stop(caller.executionId, f.plan.calculationId, 'pause')).state, 'stopping')
  assert.equal(f.stops(), 1)
  assert.ok(f.calls.includes('readOperation'))
  f.finish(75)
  await f.receipt()
  assert.equal((await recovered.stop(caller.executionId, f.plan.calculationId, 'pause')).disposition, 'saved')
  assert.equal(f.stops(), 1)
})

test('a crash before dispatch recovers only the original operation in its exact surviving native Session', async t => {
  const f = await fixture(t)
  await f.store.register('register-one', caller, f.plan)
  f.launch()
  f.loseBeforeDispatch(true)
  await assert.rejects(f.store.stop(caller.executionId, f.plan.calculationId, 'pause'), /not dispatched/)
  const original = (await f.store.read(caller.executionId, f.plan.calculationId))!.stop!.operation.operationId
  f.loseBeforeDispatch(false)
  const recovered = new ParticipantCalculations(f.options)
  assert.equal((await recovered.stop(caller.executionId, f.plan.calculationId, 'pause')).state, 'stopping')
  assert.equal((await recovered.read(caller.executionId, f.plan.calculationId))!.stop!.operation.operationId, original)
  assert.equal(f.stops(), 1)
  const lost = await fixture(t)
  await lost.store.register('register-two', caller, lost.plan)
  lost.launch(); lost.loseBeforeDispatch(true)
  await assert.rejects(lost.store.stop(caller.executionId, lost.plan.calculationId, 'pause'), /not dispatched/)
  lost.loseBeforeDispatch(false); lost.nativeSession('different-native-session')
  await assert.rejects(lost.store.stop(caller.executionId, lost.plan.calculationId, 'pause'), /binding_changed/)
  assert.equal(lost.stops(), 0)
})

test('registration refreshes current authority at final publication after material examination', async t => {
  const f = await fixture(t)
  f.owners.readPlanSupport = async (_actor, plan) => {
    f.authorize(false)
    return { state: 'supported', planDigest: calculationPlanDigest(plan), evidence: {} }
  }
  const attempt = new CalculationRegistrationAttempt()
  await assert.rejects(f.store.register('register-one', caller, f.plan, attempt), /not_authorized/)
  assert.equal(attempt.stage, 'publication_admission')
  assert.equal(attempt.effect, 'none')
  assert.equal(await f.store.read(caller.executionId, f.plan.calculationId), null)
})

test('registration distinguishes a failed private write from a lost publication result', async t => {
  const f = await fixture(t)
  const open = fs.promises.open.bind(fs.promises)
  const prepare = t.mock.method(fs.promises, 'open', async (...args: Parameters<typeof fs.promises.open>) => {
    if (args[1] === 'wx' && String(args[0]).endsWith('.tmp')) throw Error('private write interrupted')
    return open(...args)
  })
  const beforeRename = new CalculationRegistrationAttempt()
  await assert.rejects(f.store.register('first', caller, f.plan, beforeRename), /private write interrupted/)
  assert.equal(beforeRename.stage, 'publication')
  assert.equal(beforeRename.effect, 'none')
  assert.equal(await f.store.read(caller.executionId, f.plan.calculationId), null)
  prepare.mock.restore()

  const rename = fs.promises.rename.bind(fs.promises)
  const lost = t.mock.method(fs.promises, 'rename', async (...args: Parameters<typeof fs.promises.rename>) => {
    await rename(...args)
    throw new Error('reply lost after rename')
  })
  const duringRename = new CalculationRegistrationAttempt()
  await assert.rejects(f.store.register('second', caller, f.plan, duringRename), /reply lost after rename/)
  lost.mock.restore()
  assert.equal(duringRename.stage, 'publication')
  assert.equal(duringRename.effect, 'unconfirmed')
  assert.equal(duringRename.failure('second', Error('private path')).status, 'not_confirmed')
  assert.equal((await f.store.read(caller.executionId, f.plan.calculationId))?.registrationOperationId, 'second')
})

test('registration preserves confirmed publication when later owner handling fails', async t => {
  const f = await fixture(t)
  const publish = f.owners.publishRegistration
  f.owners.publishRegistration = async (actor, action, write) => {
    await publish(actor, action, write)
    throw new Error('postpublication failure')
  }
  const attempt = new CalculationRegistrationAttempt()
  await assert.rejects(f.store.register('exact-registration', caller, f.plan, attempt), /postpublication failure/)
  assert.equal(attempt.effect, 'registered')
  assert.equal(attempt.failure('exact-registration', Error('private detail')).status, 'registered_with_error')
  assert.equal((await f.store.read(caller.executionId, f.plan.calculationId))?.registrationOperationId, 'exact-registration')
})

test('an opted-in finite calculation keeps its original target on quota and returns its natural result after quota clears', async t => {
  const f = await fixture(t)
  f.plan.quotaPolicy = 'finish_local'
  await f.store.register('register-one', caller, f.plan)
  const pause = () => f.store.stop(caller.executionId, f.plan.calculationId, 'usage-limit', undefined, true)
  assert.equal((await pause()).state, 'not_launched')
  f.launch()
  const held = await pause()
  assert.equal(held.state, 'continuing')
  assert.deepEqual(held.target, f.target)
  assert.equal(held.receipt, null)
  assert.equal(held.nativeOutcome?.result?.exited, false)

  // A fresh owner recovers the same admitted policy and target from disk.
  f.hold(false)
  const reader = new ParticipantCalculations(f.options)
  assert.equal((await reader.readCurrent(caller.executionId, f.plan.calculationId))?.observation?.state, 'continuing')
  f.finish()
  await f.receipt('completed')
  f.descendants('unestablished')
  assert.equal((await reader.continuation(caller.executionId, f.plan.calculationId)).reason, 'calculation_tree_unestablished')
  f.descendants('settled')
  const result = await reader.continuation(caller.executionId, f.plan.calculationId)
  assert.equal(result.state, 'completed')
  assert.deepEqual(result.originalTarget, f.target)
  assert.equal(result.originalStop, null)
  assert.equal(result.resume, null)
  assert.deepEqual(f.calls, ['poll', 'poll', 'poll', 'poll'])
  assert.equal((await reader.read(caller.executionId, f.plan.calculationId))?.retainedTerminal?.receipt.exitCode, 0)
})

test('operator stop supersedes an opted-in quota continuation and repeated quota polls preserve the original stop', async t => {
  const f = await fixture(t)
  f.plan.quotaPolicy = 'finish_local'
  await f.store.register('register-one', caller, f.plan)
  f.launch()
  const stop = (id: string, quotaOnly: boolean) => f.store.stop(caller.executionId, f.plan.calculationId, id, undefined, quotaOnly)
  assert.equal((await stop('usage-limit', true)).state, 'continuing')
  assert.equal((await stop('operator', false)).state, 'stopping')
  assert.equal((await stop('usage-limit', true)).state, 'stopping')
  f.finish(75)
  await f.receipt('saved')
  assert.equal((await stop('operator', false)).disposition, 'saved')
  assert.equal(f.stops(), 1)
})

test('result read finds an opted-in command that finished before the quota stop ever bound its target', async t => {
  const f = await fixture(t)
  f.plan.quotaPolicy = 'finish_local'
  await f.store.register('register-one', caller, f.plan)
  f.hold(false)
  const beforeLaunch = await f.store.readCurrent(caller.executionId, f.plan.calculationId)
  assert.equal(beforeLaunch?.target, null)
  assert.deepEqual(f.calls, [])
  f.launch()
  f.finish()
  await f.receipt('completed')
  const answer = await f.store.continuation(caller.executionId, f.plan.calculationId)
  assert.equal(answer.state, 'completed')
  assert.deepEqual(answer.originalTarget, f.target)
  assert.equal(answer.originalStop, null)
  assert.deepEqual(f.calls, ['poll'])
})

test('the settled original exit and the workload verification failure stay available after quota clears', async t => {
  const f = await fixture(t)
  f.plan.quotaPolicy = 'finish_local'
  await f.store.register('local', caller, f.plan)
  f.launch()
  f.finish(2)
  const poll = () => f.store.stop(caller.executionId, f.plan.calculationId, 'quota', undefined, true)
  f.descendants('unestablished')
  const unresolvedTree = await poll()
  const record = (await f.store.read(caller.executionId, f.plan.calculationId))!
  assert.equal(hasUnverifiedLocalExit(record, unresolvedTree), false)

  f.descendants('settled')
  const settled = await poll()
  assert.equal(hasUnverifiedLocalExit(record, settled), true)
  assert.equal(settled.reason, 'calculation_workload_receipt_or_material_missing')
  assert.equal(settled.state, 'pending')
  assert.equal(settled.receipt, null)
  assert.equal(hasUnverifiedLocalExit(record, { ...settled, target: { ...f.target, itemId: 'other-item' } }), false)

  // This reader has the verified original terminal observation. A new physical
  // session cannot replace it or make a bad mathematical result into a success.
  f.hold(false)
  f.nativeSession('later-session')
  const reader = new ParticipantCalculations(f.options)
  const result = () => reader.continuation(caller.executionId, f.plan.calculationId)
  let read = await result()
  assert.equal(read.state, 'exited_without_verified_result')
  assert.equal(read.exitCode, 2)
  assert.deepEqual(read.originalTarget, f.target)
  assert.equal(read.resume, null)
  await fs.promises.writeFile(f.plan.stateReceiptPath, '{broken')
  assert.equal((await result()).reason, 'calculation_workload_receipt_invalid_json')
  await f.receipt('completed')
  read = await result()
  assert.equal(read.state, 'exited_without_verified_result')
  assert.equal(read.reason, 'calculation_nonzero_completion_exit')
  assert.equal((await reader.read(caller.executionId, f.plan.calculationId))?.retainedTerminal, null)
  assert.deepEqual(f.calls, ['poll', 'poll'])
})

test('a zero exit without the output named by the receipt does not return completed work', async t => {
  const f = await fixture(t)
  f.plan.quotaPolicy = 'finish_local'
  await f.store.register('local', caller, f.plan)
  f.launch()
  f.finish(0)
  await f.receipt('completed')
  await fs.promises.unlink(path.join(f.workspace, 'state.json'))
  const result = await f.store.continuation(caller.executionId, f.plan.calculationId)
  assert.equal(result.state, 'exited_without_verified_result')
  assert.equal(result.reason, 'calculation_workload_receipt_or_material_missing')
  assert.equal(result.exitCode, 0)
  assert.equal(result.resume, null)
  assert.deepEqual(f.calls, ['poll'])
})

test('a planned park acknowledges an exact failed command and preserves the original missing workload result', async t => {
  const f = await fixture(t)
  await f.store.register('registered', caller, f.plan)
  f.launch()
  f.finish(1)
  const command: ParticipantClosedNativeCustody['commands'][number] = { turnId: f.target.turnId, itemId: f.target.itemId,
    processId: f.target.processId, status: 'failed', exitCode: 1, descendantStatus: 'settled' }
  const { closed, execution } = closedStop(f, 1, [command])
  execution.closedNativeCustodies = {}
  const state = { executionId: caller.executionId, threadId: caller.nativeThreadId, freshness: 'fresh',
    commandCoverage: 'connection_lifetime', control: { held: true, custodyId: closed.custodyId, admittedTools: 0 }, commands: [command] }
  let boundary: ParticipantNativeExecution | null = { readManagedParticipantState: async () => state } as unknown as ParticipantNativeExecution
  const quota = {operation_id:'quota', reason:'quota'} as const
  const maintenance = {operation_id:'maintenance', reason:'maintenance'} as const
  const operator = {operation_id:'operator', reason:'operator'} as const
  let active: Array<Pick<ParticipantPause, 'operation_id' | 'reason'>> = [quota]
  const host = { lookupExecution: () => execution, boundaryForExecution: () => boundary }
  const stop = createParticipantCalculationStop(host, f.store, () => active)
  assert.equal((await stop(caller.executionId, 'quota', undefined, true)).status, 'local_terminal_unverified')
  assert.equal((await stop(caller.executionId, 'quota')).status, 'pending', 'a full park alone is not an explicit deliberate hold')
  active = [quota, maintenance, operator]
  assert.equal((await stop(caller.executionId, 'withdrawal')).status, 'pending', 'a different request cannot inherit the held policy')
  for (const pause of ['maintenance', 'operator', 'quota']) {
    const parked = await stop(caller.executionId, pause)
    assert.equal(parked.status, 'ready')
    assert.equal(parked.deliberate_pause_operation_id, pause === 'quota' ? 'maintenance' : undefined)
    const [report] = parked.calculations as CalculationDisposition[]
    assert.equal(report!.state, 'failed_without_receipt')
    assert.equal(report!.disposition, 'unresolved')
    assert.equal(report!.receipt, null)
    assert.deepEqual(report!.files, [])
    assert.deepEqual(report!.target, f.target)
  }
  state.commands = [{ ...command, processId: 'unrelated' }]
  assert.equal((await stop(caller.executionId, 'maintenance')).status, 'pending')
  state.commands = [command, { ...command, itemId: 'unregistered', status: 'inProgress', exitCode: null, descendantStatus: 'unestablished' }]
  assert.equal((await stop(caller.executionId, 'maintenance')).status, 'pending')

  const record = (await f.store.read(caller.executionId, f.plan.calculationId))!, original = record.observation!
  assert.equal(original.state, 'pending')
  assert.equal(record.retainedTerminal, null)
  const failed = (census: ParticipantClosedNativeCustody = closed) => isFailedCalculationWithoutReceipt(record, original, census)
  assert.equal(await failed(), true)
  for (const modified of [{ ...command, status: 'completed' }, { ...command, exitCode: 0 },
    { ...command, descendantStatus: 'unestablished' as const }, { ...command, turnId: 'another-turn' }]) {
    assert.equal(await failed({ ...closed, commands: [modified] }), false)
  }
  assert.equal(await failed({ ...closed, custodyId: 'other-custody' }), false)
  assert.equal(await failed({ ...closed, finalCommandSequence: 0 }), false)
  assert.equal(await isFailedCalculationWithoutReceipt(record, { ...original, reason: 'calculation_state_readback_failed' }, closed), false)
  execution.workspaceRoot=f.workspace
  const report={...original,calculation_id:record.plan.calculationId}
  const archived=await inspectFailedRegistration(record.missionId,execution,[closed],record,report)
  assert.equal(archived.absent_receipt_path,record.plan.stateReceiptPath)
  const continuation = await f.store.continuation(caller.executionId, f.plan.calculationId)
  assert.equal(continuation.state, 'exited_without_verified_result')
  assert.equal(continuation.exitCode, 1)
  assert.equal(continuation.resume, null)

  execution.closedNativeCustodies[closed.custodyId] = closed
  execution.nativeCustodyId = state.control.custodyId = 'replacement-session'
  state.commands = []
  const recovered = await stop(caller.executionId, 'quota')
  assert.equal(recovered.status, 'ready')
  assert.equal(recovered.deliberate_pause_operation_id, 'maintenance')
  assert.equal((recovered.calculations as CalculationDisposition[])[0]!.state, 'failed_without_receipt')
  active = [{operation_id:'next-denial',reason:'quota'}]
  const restarted = createParticipantCalculationStop(host, new ParticipantCalculations(f.options), () => active)
  const nextQuota = await restarted(caller.executionId, 'next-denial', undefined, true)
  assert.equal(nextQuota.status, 'ready')
  assert.equal(nextQuota.deliberate_pause_operation_id, undefined)
  const [ended] = nextQuota.calculations as CalculationDisposition[]
  assert.equal(ended!.state, 'failed_without_receipt')
  assert.equal(ended!.disposition, 'unresolved')
  assert.equal(ended!.receipt, null)
  assert.deepEqual(ended!.files, [])
  state.commands = [{ ...command, itemId:'new-current-command', exitCode:null, status:'inProgress', descendantStatus:'unestablished' }]
  assert.equal((await restarted(caller.executionId, 'next-denial', undefined, true)).status, 'pending')
  state.commands = []
  execution.closedNativeCustodies[closed.custodyId] = { ...closed, commands: [{ ...command, exitCode: 0 }] }
  assert.equal((await restarted(caller.executionId, 'next-denial', undefined, true)).status, 'pending', 'a different terminal cannot settle the old registration')
  execution.closedNativeCustodies[closed.custodyId] = closed
  execution.nativeCustodyId = closed.custodyId
  boundary = null
  active = [quota, maintenance, operator]
  assert.equal((await stop(caller.executionId, 'maintenance', closed.custodyId)).status, 'ready')
  assert.equal((await stop(caller.executionId, 'withdrawal', closed.custodyId)).status, 'pending')
  const mixed = await stop(caller.executionId, 'quota', closed.custodyId)
  assert.equal(mixed.status, 'ready')
  assert.equal(mixed.deliberate_pause_operation_id, 'maintenance')
  assert.equal((mixed.calculations as CalculationDisposition[])[0]!.state, 'failed_without_receipt')
  active = [quota]
  assert.equal((await stop(caller.executionId, 'quota', closed.custodyId)).status, 'ready')
  active = [maintenance]
  assert.equal((await stop(caller.executionId, 'quota', closed.custodyId)).status, 'pending')
  active = [quota, operator]
  await f.receipt('saved')
  await fs.promises.unlink(path.join(f.workspace, 'state.json'))
  assert.equal(matchesFailedCalculationExit(record, original, closed), true, 'later files do not replace the original failed command')
  replayFailedRegistration(record.missionId,execution,[closed],archived,report)
  for (const change of [{absent_receipt_path:'another-receipt'}, {calculation_id:'another-registration'},
    {registration_sha256:'0'.repeat(64)}, {report_sha256:'0'.repeat(64)}]) {
    assert.throws(()=>replayFailedRegistration(record.missionId,execution,[closed],{...archived,...change},report),/original_changed/)
  }
  assert.throws(()=>replayFailedRegistration('different-mission',execution,[closed],archived,report),/original_changed/)
  await assert.rejects(inspectFailedRegistration(record.missionId,execution,[closed],record,report),/unconfirmed/)
  assert.equal(await failed(), false, 'a present receipt with missing material remains a separate recovery subject')
  assert.equal((await stop(caller.executionId, 'quota', closed.custodyId)).status, 'pending')
  assert.equal((await stop(caller.executionId, 'operator', closed.custodyId)).status, 'pending')
  assert.ok(f.calls.every(call => call === 'poll'))
})

test('inspectFailedRegistration and replayFailedRegistration verify parked failed_without_receipt reports while keeping hasUnverifiedLocalExit strict', async t => {
  const f = await fixture(t)
  await f.store.register('registered', caller, f.plan)
  f.launch()
  f.finish(1)
  const command: ParticipantClosedNativeCustody['commands'][number] = { turnId: f.target.turnId, itemId: f.target.itemId,
    processId: f.target.processId, status: 'failed', exitCode: 1, descendantStatus: 'settled' }
  const { closed, execution } = closedStop(f, 1, [command])
  execution.workspaceRoot = f.workspace
  execution.closedNativeCustodies = {}
  const observed = await f.store.stop(caller.executionId, f.plan.calculationId, 'operator-hold')
  assert.equal(observed.state, 'pending')
  const record = (await f.store.read(caller.executionId, f.plan.calculationId))!, original = record.observation!
  assert.equal(original.state, 'pending')
  assert.equal(hasUnverifiedLocalExit(record, original), true)
  assert.equal(hasUnverifiedLocalExit(record, { ...original, state: 'failed_without_receipt' }), false)

  const parkedReport = { ...original, state: 'failed_without_receipt' as const, calculation_id: record.plan.calculationId }
  const archived = await inspectFailedRegistration(record.missionId, execution, [closed], record, parkedReport)
  assert.equal(archived.calculation_id, record.plan.calculationId)
  assert.equal(archived.absent_receipt_path, record.plan.stateReceiptPath)
  assert.deepEqual(archived.failed_registration, record)
  replayFailedRegistration(record.missionId, execution, [closed], archived, parkedReport)

  // A fresh read-only terminal poll UUID in the parked report still matches the persisted pending observation.
  const repolledReport = { ...parkedReport, nativeOutcome: { ...parkedReport.nativeOutcome!, operationId: randomUUID() } }
  const repolledArchived = await inspectFailedRegistration(record.missionId, execution, [closed], record, repolledReport)
  replayFailedRegistration(record.missionId, execution, [closed], repolledArchived, repolledReport)

  // Wrong record.observation state, wrong report state, or tampered fields fail closed.
  await assert.rejects(inspectFailedRegistration(record.missionId, execution, [closed],
    { ...record, observation: null }, parkedReport), /unconfirmed/)
  for (const badState of ['failed_without_receipt', 'stopped', 'not_launched'] as const) {
    const tamperedRecord = { ...record, observation: { ...original, state: badState } }
    await assert.rejects(inspectFailedRegistration(record.missionId, execution, [closed], tamperedRecord, parkedReport), /unconfirmed/)
    assert.throws(() => replayFailedRegistration(record.missionId, execution, [closed],
      { ...archived, failed_registration: tamperedRecord }, parkedReport), /original_changed/)
  }
  for (const badReportState of ['stopped', 'not_launched', 'continuing'] as const) {
    await assert.rejects(inspectFailedRegistration(record.missionId, execution, [closed], record,
      { ...parkedReport, state: badReportState }), /unconfirmed/)
  }
  await assert.rejects(inspectFailedRegistration(record.missionId, execution, [closed], record,
    { ...parkedReport, reason: 'calculation_state_readback_failed' }), /unconfirmed/)
  const pendingReport = { ...original, calculation_id: record.plan.calculationId }
  assert.throws(() => replayFailedRegistration(record.missionId, execution, [closed], archived, pendingReport), /original_changed/)
  for (const change of [{ absent_receipt_path: 'another-receipt' }, { calculation_id: 'another-registration' },
    { registration_sha256: '0'.repeat(64) }, { report_sha256: '0'.repeat(64) }]) {
    assert.throws(() => replayFailedRegistration(record.missionId, execution, [closed], { ...archived, ...change }, parkedReport), /original_changed/)
  }

  // A present receipt rejects live inspection while replay of already-archived failure stays invariant.
  await f.receipt('saved')
  await fs.promises.unlink(path.join(f.workspace, 'state.json'))
  await assert.rejects(inspectFailedRegistration(record.missionId, execution, [closed], record, parkedReport), /unconfirmed/)
  replayFailedRegistration(record.missionId, execution, [closed], archived, parkedReport)
})

test('new registrations default to finish_local, retain explicit checkpoint, and require matching support', async t => {
  const f = await fixture(t)
  await assert.rejects(f.store.register('bad-policy', caller, { ...f.plan, quotaPolicy: 'anything' }), /calculation_quota_policy_invalid/)
  const registered = await f.store.register('register-one', caller, f.plan)
  assert.equal(registered.plan.quotaPolicy, 'finish_local')
  assert.equal(registered.admission.planDigest, calculationPlanDigest(registered.plan))
  f.launch()
  assert.deepEqual(await new ParticipantCalculations(f.options).register('register-one', caller, f.plan), registered)
  await assert.rejects(f.store.register('register-one', caller, { ...f.plan, quotaPolicy: 'checkpoint' }), /calculation_registration_reused/)
  assert.equal((await f.store.stop(caller.executionId, f.plan.calculationId, 'quota', undefined, true)).state, 'continuing')
  assert.equal(f.stops(), 0)

  const checkpoint = await fixture(t)
  const checkpointPlan = { ...checkpoint.plan, quotaPolicy: 'checkpoint' as const }
  assert.equal((await checkpoint.store.register('checkpoint', caller, checkpointPlan)).plan.quotaPolicy, 'checkpoint')
  await assert.rejects(checkpoint.store.register('checkpoint', caller, { ...checkpointPlan, quotaPolicy: 'finish_local' }),
    /calculation_registration_reused/)
  checkpoint.launch()
  assert.equal((await checkpoint.store.stop(caller.executionId, checkpointPlan.calculationId, 'quota', undefined, true)).state, 'stopping')
  assert.equal(checkpoint.stops(), 1)

  const unsupported = await fixture(t)
  unsupported.owners.readPlanSupport = async (_caller, plan) => {
    const stalePlan = { ...plan }
    delete stalePlan.quotaPolicy
    return { state: 'supported', planDigest: calculationPlanDigest(stalePlan), evidence: {} }
  }
  await assert.rejects(unsupported.store.register('stale-admission', caller, unsupported.plan), /calculation_source_support_binding_changed/)
  assert.equal(await unsupported.store.read(caller.executionId, unsupported.plan.calculationId), null)
  unsupported.owners.readPlanSupport = async (_caller, plan) => ({ state: 'unverified', planDigest: calculationPlanDigest(plan), evidence: {} })
  await unsupported.store.register('unverified', caller, unsupported.plan)
  unsupported.launch()
  assert.equal((await unsupported.store.stop(caller.executionId, unsupported.plan.calculationId, 'quota', undefined, true)).reason,
    'calculation_source_or_stopping_support_unverified')
  assert.equal(unsupported.stops(), 0)
})

test('a retained registration that omitted its quota policy replays unchanged and still checkpoints after restart', async t => {
  const f = await fixture(t)
  const record = await f.store.register('original', caller, f.plan)
  // Recreate the previously admitted on-disk plan, including its historical digest.
  delete record.plan.quotaPolicy
  record.admission.planDigest = calculationPlanDigest(record.plan)
  const key = (value: string) => createHash('sha256').update(JSON.stringify(value)).digest('hex')
  const file = path.join(f.options.directory, key(caller.executionId), key(f.plan.calculationId) + '.json')
  const before = JSON.stringify(record)
  await fs.promises.writeFile(file, before)
  f.launch()
  const reopened = new ParticipantCalculations(f.options)
  assert.deepEqual(await reopened.register('original', caller, f.plan), record)
  await assert.rejects(reopened.register('original', caller, { ...f.plan, quotaPolicy: 'finish_local' }), /calculation_registration_reused/)
  assert.equal(await fs.promises.readFile(file, 'utf8'), before)
  assert.equal((await reopened.stop(caller.executionId, f.plan.calculationId, 'quota', undefined, true)).state, 'stopping')
  assert.equal(f.stops(), 1)
  const after = await reopened.read(caller.executionId, f.plan.calculationId)
  assert.deepEqual(after?.plan, record.plan)
  assert.equal(after?.admission.planDigest, record.admission.planDigest)
})

test('concurrent managed launch requests and retries after a lost reply issue one permit for one submitted plan', async t => {
  const f = await fixture(t)
  const request = (store: ParticipantCalculations, operationId: string, plan = f.plan) =>
    store.requestLaunch(operationId, caller, plan, new CalculationRegistrationAttempt())

  const replies = await Promise.all([request(f.store, 'launch-first'), request(f.store, 'launch-concurrent')])
  const permits = replies.filter(reply => reply.managed_calculation_launch !== undefined)
  assert.equal(permits.length, 1)
  assert.equal(permits[0]!.status, 'launch_requested')
  const pending = replies.find(reply => reply !== permits[0])!
  assert.equal(pending.status, 'launch_unconfirmed')
  const reopened = new ParticipantCalculations(f.options)
  const unknown = await request(reopened, 'replay-lost-launch')
  assert.equal(unknown.status, 'launch_unconfirmed', 'a lost reply cannot prove that no child was started')
  assert.equal(unknown.managed_calculation_launch, undefined)

  f.launch()
  const original = await request(reopened, 'replay-running-launch')
  assert.equal(original.status, 'existing_launch')
  assert.equal(original.managed_calculation_launch, undefined)
  assert.deepEqual(original.target, f.target)
  await assert.rejects(request(reopened, 'changed-launch', { ...f.plan, parameters: { total: 101 } }), /calculation_registration_reused/)
  assert.equal((await reopened.read(caller.executionId, f.plan.calculationId))?.plan.parameters.total, 100)
  assert.equal(f.stops(), 0)
})

test('managed launch refuses unverified support and preserves a manual registration as prepare-only', async t => {
  const f = await fixture(t)
  f.owners.readPlanSupport = async (_caller, plan) => ({ state: 'unverified', planDigest: calculationPlanDigest(plan), evidence: {} })
  await assert.rejects(f.store.requestLaunch('unsupported', caller, f.plan), /calculation_launch_support_required/)
  assert.equal(await f.store.read(caller.executionId, f.plan.calculationId), null)
  const manual = await f.store.register('manual', caller, f.plan)
  assert.equal(manual.automaticLaunch, undefined)
  await assert.rejects(f.store.requestLaunch('attempt-to-redeploy', caller, f.plan), /calculation_registration_reused/)
  assert.deepEqual(await f.store.read(caller.executionId, f.plan.calculationId), manual)
})

test('managed launch can replace a missing dispatch only after an exclusive original native interval proves no command started', async t => {
  const f = await fixture(t)
  const first = await f.store.requestLaunch('first-launch', caller, f.plan)
  assert.equal(first.status, 'launch_requested')
  let proof = true
  const consulted: string[] = []
  f.owners.canRetryUnlaunched = async (actual, operation, scope) => {
    assert.deepEqual(actual, caller)
    assert.deepEqual(scope, { custodyId: 'native-session-one', afterCommandSequence: 0 })
    consulted.push(operation)
    return proof
  }
  const reopened = new ParticipantCalculations(f.options)
  const retried = await reopened.requestLaunch('recovered-original-call', caller, f.plan)
  assert.equal(retried.status, 'launch_requested')
  assert.deepEqual(retried.managed_calculation_launch, first.managed_calculation_launch)
  proof = false
  const stillUncertain = await reopened.requestLaunch('another-call', caller, f.plan)
  assert.equal(stillUncertain.status, 'launch_unconfirmed')
  assert.equal(stillUncertain.managed_calculation_launch, undefined)
  f.launch()
  const found = await reopened.requestLaunch('already-ran', caller, f.plan)
  assert.equal(found.status, 'existing_launch')
  assert.deepEqual(found.target, f.target)
  assert.deepEqual(consulted, ['recovered-original-call', 'another-call'])
})

test('leader exit alone cannot resolve the pause; final completion is preserved instead of resumed', async t => {
  const f = await fixture(t)
  await f.store.register('register-one', caller, f.plan)
  f.launch()
  f.finish()
  await f.receipt('completed')
  f.descendants('unestablished')
  assert.equal((await f.store.stop(caller.executionId, f.plan.calculationId, 'pause')).reason, 'calculation_tree_unestablished')
  f.descendants('settled')
  assert.equal((await f.store.stop(caller.executionId, f.plan.calculationId, 'pause')).disposition, 'completed')
  const continuation = await f.store.continuation(caller.executionId, f.plan.calculationId)
  assert.equal(continuation.state, 'completed')
  assert.equal(continuation.resume, null)
  assert.equal(f.stops(), 0)
})

test('a stale run receipt and changed saved payload cannot be promoted to usable continuation', async t => {
  const f = await fixture(t)
  await f.store.register('register-one', caller, f.plan)
  f.launch()
  f.finish(75)
  await f.receipt()
  const content = JSON.parse(await fs.promises.readFile(f.plan.stateReceiptPath, 'utf8'))
  await fs.promises.writeFile(f.plan.stateReceiptPath, JSON.stringify({ ...content, runToken: 'a-previous-execution-token' }))
  assert.equal((await f.store.stop(caller.executionId, f.plan.calculationId, 'pause')).state, 'pending')
  await fs.promises.writeFile(f.plan.stateReceiptPath, JSON.stringify(content))
  assert.equal((await f.store.stop(caller.executionId, f.plan.calculationId, 'pause')).disposition, 'saved')
  await fs.promises.appendFile(content.files[0].path, 'changed')
  await assert.rejects(f.store.continuation(caller.executionId, f.plan.calculationId), /saved_file_unavailable/)
})

test('later read failure retains terminal files and cannot launder a changed terminal receipt', async t => {
  const f = await fixture(t)
  await f.store.register('register-one', caller, f.plan)
  f.launch()
  f.finish(75)
  await f.receipt()
  const saved = await f.store.stop(caller.executionId, f.plan.calculationId, 'pause')
  assert.equal(saved.disposition, 'saved')
  const content = await fs.promises.readFile(f.plan.stateReceiptPath, 'utf8')
  await fs.promises.writeFile(f.plan.stateReceiptPath, '{broken')
  assert.equal((await f.store.stop(caller.executionId, f.plan.calculationId, 'pause')).state, 'pending')
  const protectedWork = await f.store.protectedMaterials(caller.executionId)
  assert.deepEqual(protectedWork[0]!.savedOrFinalFiles, saved.files)
  const changed = { ...JSON.parse(content), revision: 2, disposition: 'completed', continuation: null }
  await fs.promises.writeFile(f.plan.stateReceiptPath, JSON.stringify(changed))
  assert.equal((await f.store.stop(caller.executionId, f.plan.calculationId, 'pause')).reason, 'calculation_terminal_receipt_changed')
  await fs.promises.writeFile(f.plan.stateReceiptPath, content)
  assert.equal((await f.store.stop(caller.executionId, f.plan.calculationId, 'pause')).disposition, 'saved')
  assert.equal((await f.store.continuation(caller.executionId, f.plan.calculationId)).state, 'saved')
})

async function savedDeliveryFixture(t: test.TestContext, bytes: number) {
  const f = await fixture(t)
  await f.store.register('saved-registration', caller, f.plan)
  f.launch(); f.finish(75); await f.receipt()
  const receipt = JSON.parse(await fs.promises.readFile(f.plan.stateReceiptPath, 'utf8'))
  const sourcePath = receipt.files[0].path as string
  const sourceFile = await fs.promises.open(sourcePath, 'r+')
  try {
    await sourceFile.truncate(bytes)
    if (bytes > 0) await sourceFile.write(Buffer.from([91]), 0, 1, bytes - 1)
    await sourceFile.sync()
  } finally { await sourceFile.close() }
  receipt.files[0].size = bytes
  receipt.files[0].identity = 'workload-owned-saved-identity'
  await fs.promises.writeFile(f.plan.stateReceiptPath, JSON.stringify(receipt))
  const stopped = await f.store.stop(caller.executionId, f.plan.calculationId, 'save-boundary')
  assert.equal(stopped.disposition, 'saved')
  const recipient = await f.addWorkspace('delivery-recipient')
  const prepared = await f.store.prepareDelivery('delivery-prepare', recipient, caller.executionId, f.plan.calculationId)
  return { ...f, recipient, prepared, sourcePath, basis: calculationSavedBasis(stopped.receipt!, caller.executionId) }
}
async function fileDigest(filename: string): Promise<string> {
  const hash = createHash('sha256')
  for await (const bytes of fs.createReadStream(filename)) hash.update(bytes)
  return hash.digest('hex')
}

test('one delivery run crosses advance boundaries and preserves the original saved basis and exact local bytes', { skip: process.platform !== 'linux' }, async t => {
  const f = await savedDeliveryFixture(t, 72 * 1024 * 1024 + 17)
  const deliveryId = f.prepared.deliveryId as string
  let observedProgress = 0
  const result = await f.store.runDelivery('delivery-run', f.recipient, deliveryId, 0, async () => {
    // This read must remain available while the run owns its control action.
    const current = await f.store.readDelivery(f.recipient, deliveryId)
    observedProgress = Math.max(observedProgress, Number(current.bytesCommitted))
    return false
  })
  assert.equal(result.runState, 'completed')
  assert.ok(observedProgress >= 64 * 1024 * 1024)
  assert.deepEqual((result.source as { basis: unknown }).basis, f.basis)
  const local = (result.resumeMaterials as NonNullable<CalculationPlan['resumeMaterials']>).files[0]!
  assert.equal(local.sourcePath, f.sourcePath)
  assert.equal(path.dirname(local.path), f.owners.workspaceRoot(f.recipient))
  assert.equal(await fileDigest(local.path), await fileDigest(f.sourcePath))
  assert.deepEqual(await f.store.runDelivery('delivery-run', f.recipient, deliveryId, 0, async () => true), result)
  assert.equal((await fs.promises.stat(local.path)).nlink, 1)
})

test('delivery pauses at a durable chunk, remains readable, and a new Host run continues its saved work', { skip: process.platform !== 'linux' }, async t => {
  const f = await savedDeliveryFixture(t, 20 * 1024 * 1024 + 3)
  const deliveryId = f.prepared.deliveryId as string
  const suspended = await f.store.runDelivery('before-maintenance', f.recipient, deliveryId, 0, async () => {
    return Number((await f.store.readDelivery(f.recipient, deliveryId)).bytesCommitted) >= 8 * 1024 * 1024
  })
  assert.equal(suspended.runState, 'suspended')
  assert.equal(suspended.bytesCommitted, 8 * 1024 * 1024)
  assert.equal(suspended.pendingOriginalStep, null)
  assert.equal(suspended.resumeMaterials, null)
  const recovered = new ParticipantCalculations(f.options)
  assert.deepEqual(await recovered.runDelivery('before-maintenance', f.recipient, deliveryId, 0, async () => false), suspended)
  const stale = await recovered.runDelivery('stale-continuation', f.recipient, deliveryId, 0, async () => false)
  assert.equal(stale.runState, 'not_started')
  assert.equal(stale.reason, 'delivery_revision_changed')
  assert.equal(stale.bytesCommitted, suspended.bytesCommitted)
  const finished = await recovered.runDelivery('after-maintenance', f.recipient, deliveryId, suspended.revision as number, async () => false)
  assert.equal(finished.runState, 'completed')
  const local = (finished.resumeMaterials as NonNullable<CalculationPlan['resumeMaterials']>).files[0]!
  assert.equal(await fileDigest(local.path), await fileDigest(f.sourcePath))
})

test('a lost publication reply reconciles the same no-clobber file without linking a replacement', { skip: process.platform !== 'linux' }, async t => {
  const f = await savedDeliveryFixture(t, 8193)
  const deliveryId = f.prepared.deliveryId as string
  const link = fs.promises.link.bind(fs.promises)
  let links = 0
  const injected = t.mock.method(fs.promises, 'link', async (...args: Parameters<typeof fs.promises.link>) => {
    await link(...args); links++
    if (links === 1) throw new Error('injected lost publication reply')
  })
  await assert.rejects(f.store.runDelivery('publication-run', f.recipient, deliveryId, 0, async () => false), /lost publication reply/)
  const pending = await f.store.readDelivery(f.recipient, deliveryId)
  assert.equal((pending.pendingOriginalStep as { kind: string }).kind, 'publish')
  assert.equal(pending.resumeMaterials, null)
  const completed = await new ParticipantCalculations(f.options).runDelivery('publication-run', f.recipient, deliveryId, 0, async () => false)
  assert.equal(completed.runState, 'completed')
  assert.equal(links, 1)
  injected.mock.restore()
  const local = (completed.resumeMaterials as NonNullable<CalculationPlan['resumeMaterials']>).files[0]!
  assert.equal((await fs.promises.stat(local.path)).nlink, 1)
  assert.equal(await fileDigest(local.path), await fileDigest(f.sourcePath))
})

test('an interrupted durable chunk reconciles its original extent without repeating the copied prefix', { skip: process.platform !== 'linux' }, async t => {
  const f = await savedDeliveryFixture(t, 20 * 1024 * 1024 + 1)
  const deliveryId = f.prepared.deliveryId as string
  const open = fs.promises.open.bind(fs.promises)
  let interrupt = true
  const writes: number[] = []
  const injected = t.mock.method(fs.promises, 'open', async (...args: Parameters<typeof fs.promises.open>) => {
    const file = await open(...args)
    if (String(args[0]).endsWith('.partial')) {
      const write = file.write
      Object.defineProperty(file, 'write', { value: async (...parameters: unknown[]) => {
        const result = await Reflect.apply(write, file, parameters)
        writes.push(Number(parameters[3]))
        if (interrupt) { interrupt = false; await file.sync(); throw new Error('injected loss after durable chunk write') }
        return result
      } })
    }
    return file
  })
  await assert.rejects(f.store.runDelivery('original-delivery-run', f.recipient, deliveryId, 0, async () => false), /injected loss/)
  const pending = await f.store.readDelivery(f.recipient, deliveryId)
  assert.equal(pending.bytesCommitted, 0)
  assert.equal((pending.pendingOriginalStep as { length: number }).length, 8 * 1024 * 1024)
  const recovered = new ParticipantCalculations(f.options)
  const completed = await recovered.runDelivery('original-delivery-run', f.recipient, deliveryId, 0, async () => false)
  assert.equal(completed.runState, 'completed')
  assert.equal(writes.filter(offset => offset === 0).length, 1, 'saved full first chunk is verified and reused')
  injected.mock.restore()
  const local = (completed.resumeMaterials as NonNullable<CalculationPlan['resumeMaterials']>).files[0]!
  assert.equal(await fileDigest(local.path), await fileDigest(f.sourcePath))
})

test('delivery preserves an occupied destination and refuses changed source or completed local material', { skip: process.platform !== 'linux' }, async t => {
  const f = await savedDeliveryFixture(t, 4096)
  const deliveryId = f.prepared.deliveryId as string
  const leaf = '.rh-saved-' + createHash('sha256').update(JSON.stringify(deliveryId)).digest('hex') + '-0'
  const destination = path.join(f.owners.workspaceRoot(f.recipient), leaf)
  await fs.promises.writeFile(destination, 'unrelated existing result', { mode: 0o600 })
  await assert.rejects(f.store.runDelivery('occupied-run', f.recipient, deliveryId, 0, async () => false), /destination_exists/)
  assert.equal(await fs.promises.readFile(destination, 'utf8'), 'unrelated existing result')
  assert.equal((await f.store.readDelivery(f.recipient, deliveryId)).resumeMaterials, null)
  const changed = await savedDeliveryFixture(t, 16 * 1024 * 1024)
  const suspended = await changed.store.runDelivery('save-partial', changed.recipient, changed.prepared.deliveryId as string, 0, async () =>
    Number((await changed.store.readDelivery(changed.recipient, changed.prepared.deliveryId as string)).bytesCommitted) >= 8 * 1024 * 1024)
  await fs.promises.appendFile(changed.sourcePath, 'changed')
  await assert.rejects(changed.store.runDelivery('changed-source', changed.recipient, changed.prepared.deliveryId as string, suspended.revision as number, async () => false), /saved_file_unavailable|source_changed/)
  assert.equal((await changed.store.readDelivery(changed.recipient, changed.prepared.deliveryId as string)).bytesCommitted, 8 * 1024 * 1024)
  const good = await savedDeliveryFixture(t, 123)
  const done = await good.store.runDelivery('good-run', good.recipient, good.prepared.deliveryId as string, 0, async () => false)
  const local = (done.resumeMaterials as NonNullable<CalculationPlan['resumeMaterials']>).files[0]!
  await fs.promises.appendFile(local.path, 'changed')
  await assert.rejects(good.store.readDelivery(good.recipient, good.prepared.deliveryId as string), /delivered_material_changed/)
})

// This child really computes, receives SIGINT, saves durable arithmetic and
// resumes those bytes. The injected transport represents the native owner;
// its namespace/supervisor receipt is qualified separately, not inferred here.
const shellQuote = (value: string): string => "'" + value.replaceAll("'", "'\"'\"'") + "'"
const cooperativeSource = "exec " + shellQuote(process.execPath) + " <<'RH_CALCULATION_FIXTURE'\n" + "const fs = require('node:fs'); const path = require('node:path'); const crypto = require('node:crypto');\nconst p = JSON.parse(process.env.RH_CALCULATION_STATE);\nconst hash = b => 'sha256:' + crypto.createHash('sha256').update(b).digest('hex');\nlet n = 0, sum = 0, stopping = false;\nif (p.resumeFrom) {\n  const file = p.resumeFrom.files[0], local = p.resumeMaterials ? p.resumeMaterials.files.find(m => m.sourcePath === file.path && m.size === file.size && m.identity === file.identity) : null; if (p.resumeMaterials && !local) throw Error('missing local saved binding'); const bytes = fs.readFileSync(local ? local.path : file.path), saved = JSON.parse(bytes);\n  if (bytes.length !== file.size || hash(bytes) !== file.identity || saved.source !== p.sourceIdentity ||\n      saved.total !== p.parameters.total || saved.n !== p.resumeFrom.progress.completed) throw Error('incompatible saved work');\n  n = saved.n; sum = saved.sum;\n  fs.appendFileSync(p.progress.reference, 'resumed-through:' + n + '\\n');\n}\nprocess.on('SIGINT', () => { stopping = true; });\nfunction durable(file, bytes) { const tmp = file + '.tmp'; const fd = fs.openSync(tmp, 'w', 0o600); fs.writeFileSync(fd, bytes); fs.fsyncSync(fd); fs.closeSync(fd); fs.renameSync(tmp, file); const directory = fs.openSync(path.dirname(file), 'r'); fs.fsyncSync(directory); fs.closeSync(directory); }\nfunction finish(disposition, code) {\n  const file = path.join(path.dirname(p.stateReceiptPath), p.runToken + '.state.json');\n  const bytes = Buffer.from(JSON.stringify({source:p.sourceIdentity,total:p.parameters.total,n,sum})); durable(file,bytes);\n  durable(p.stateReceiptPath, JSON.stringify({schemaVersion:'workstation_control.rh_calculation_state.v1',\n    calculationId:p.calculationId,runToken:p.runToken,sourceIdentity:p.sourceIdentity,parameters:p.parameters,inputs:p.inputs,\n    revision:1,disposition,exitCode:code,progress:{completed:n,total:p.parameters.total},\n    files:[{path:file,size:bytes.length,identity:hash(bytes)}],continuation:disposition==='saved'?'Continue the saved next counter and accumulator':null,\n    resumedFrom:p.resumeFrom,resumedMaterials:p.resumeMaterials}));\n  process.exit(code);\n}\nfunction step() { if(stopping) return finish('saved',75); for(let count=0;count<5 && n<p.parameters.total;count++,n++) sum+=n; fs.appendFileSync(p.progress.reference,String(n)+'\\n'); if(n===p.parameters.total) return finish('completed',0); setTimeout(step,2); }\nstep();" + "\nRH_CALCULATION_FIXTURE\n"

function canonicalFixture(value: unknown): string {
  if (Array.isArray(value)) return '[' + value.map(canonicalFixture).join(',') + ']'
  if (value !== null && typeof value === 'object') {
    const item = value as Record<string, unknown>
    return '{' + Object.keys(item).sort().map(key => JSON.stringify(key) + ':' + canonicalFixture(item[key])).join(',') + '}'
  }
  const encoded = JSON.stringify(value)
  if (encoded === undefined) throw new Error('fixture JSON value required')
  return encoded
}

async function inlineLifecycle(t: test.TestContext, program: string, deployment?: CalculationDeployment) {
  const f = await fixture(t)
  if (deployment) f.store = new ParticipantCalculations({ ...f.options, deployment })
  f.nativeSession('fixture-native-session')
  await fs.promises.writeFile(f.source, program, { mode: 0o400 })
  const sourceText = await fs.promises.readFile(f.source, 'utf8')
  const source = { reference: 'capture-artifact:fixture-program#0', identity: 'sha256:' + createHash('sha256').update(sourceText).digest('hex') }
  const materialReadback = { mission_id: 'rh', materials: [{ reference: source.reference, requested_identity: source.identity,
    actual_identity: source.identity, state: 'bound', text: sourceText, content_rehashed: true }] }
  const operations = new ParticipantOperationCustody(path.join(f.root, 'operations'))
  const witnesses: CalculationDemonstrationWitness[] = []
  const runs = new Map<string, {
    original: CalculationOriginal; child: ChildProcess; done: Promise<number | null>;
    exited: boolean; exitCode: number | null; errors: string;
  }>()
  const effects = new Map<string, ManagedParticipantCommandOutcome>()
  let interrupts = 0
  const groupExists = (pid: number): boolean => { try { process.kill(-pid, 0); return true } catch (error) { if ((error as NodeJS.ErrnoException).code === 'ESRCH') return false; throw error } }
  t.after(() => { for (const run of runs.values()) if (run.child.pid && groupExists(run.child.pid)) process.kill(-run.child.pid, 'SIGKILL') })
  function makePlan(name: string, total = 600, resumeFrom: CalculationPlan['resumeFrom'] = null,
    actor = caller, resumeMaterials: CalculationPlan['resumeMaterials'] = null): CalculationPlan {
    const runToken = randomUUID()
    const workspace = f.owners.workspaceRoot(actor)
    const plan: CalculationPlan = { ...f.plan, calculationId: name, runToken, source, parameters: { total }, resumeFrom, resumeMaterials, cwd: workspace,
      progress: { reference: path.join(workspace, name + '.progress'), identity: runToken },
      stateReceiptPath: path.join(workspace, name + '.receipt.json'),
      qualification: { ...f.plan.qualification, sourceIdentity: source.identity, evidence: witnesses.map(witness => witness.reference) } }
    plan.command = calculationInlineCommand(sourceText, plan)
    return plan
  }
  function launch(plan: CalculationPlan, actor = caller) {
    const metadata = { calculationId: plan.calculationId, runToken: plan.runToken, sourceIdentity: plan.source.identity,
      parameters: plan.parameters, inputs: plan.inputs, progress: plan.progress, stateReceiptPath: plan.stateReceiptPath,
      resumeFrom: plan.resumeFrom ?? null, resumeMaterials: plan.resumeMaterials ?? null }
    const encoded = canonicalFixture(metadata)
    assert.equal(plan.command, 'exec env RH_CALCULATION_STATE=' + shellQuote(encoded) + ' /bin/sh -c ' + shellQuote(sourceText))
    // Use the native tool's real outer-shell shape, not a direct env launch
    // that bypasses the command wrapper. Both exec boundaries preserve the
    // cooperative workload's actual exit status after group SIGINT.
    const child = spawn('/bin/sh', ['-c', plan.command], { cwd: plan.cwd, detached: true, stdio: ['ignore', 'ignore', 'pipe'],
      ...(deployment ? { env: { PATH: '/usr/bin:/bin' } } : {}) })
    const original: CalculationOriginal = { command: plan.command, cwd: plan.cwd, sourceCommandMatches: true,
      target: { ...actor, turnId: 'turn-' + plan.runToken, itemId: 'item-' + plan.runToken, processId: String(child.pid) } }
    const run = { original, child, done: Promise.resolve<number | null>(null), exited: false, exitCode: null as number | null, errors: '' }
    child.stderr!.on('data', chunk => { run.errors += chunk.toString() })
    run.done = new Promise<number | null>((resolve, reject) => { child.once('error', reject); child.once('exit', (code, signal) => { run.exited = true; run.exitCode = code; if (signal) run.errors += 'signal=' + signal; resolve(code) }) })
    runs.set(original.target.itemId, run)
    return run
  }
  f.owners.findOriginal = async (_binding, plan) => ({ fresh: true, complete: true,
    matches: [...runs.values()].map(run => run.original).filter(original => original.command === plan.command && original.cwd === plan.cwd) })
  f.owners.readPlanSupport = async (_binding, plan) => verifyCalculationPlanSupport('rh', plan, materialReadback, witnesses)
  f.owners.control = async (target, operation) => {
    const run = runs.get(target.itemId)!
    assert.deepEqual(target, run.original.target)
    if (operation.action === 'readOperation') return effects.get(operation.operationId) ?? {
      executionId: target.executionId, custodyId: 'fixture-native-session', operationId: operation.operationId, state: 'absent', reason: null, result: null }
    const previous = effects.get(operation.operationId)
    if (previous) return previous
    let controlApplied = false
    if (operation.action === 'interrupt') {
      assert.equal(operation.custodyId, 'fixture-native-session')
      process.kill(-run.child.pid!, 'SIGINT'); interrupts++; controlApplied = true
    } else assert.equal(operation.action, 'poll')
    const outcome: ManagedParticipantCommandOutcome = { executionId: target.executionId, custodyId: 'fixture-native-session',
      operationId: operation.operationId, state: 'completed', reason: null,
      result: { itemId: target.itemId, processId: target.processId, turnId: target.turnId, exited: run.exited, exitCode: run.exitCode,
        descendantStatus: run.exited && !groupExists(run.child.pid!) ? 'settled' : 'unestablished',
        controlApplied, output: '', totalOutputBytes: 0, omittedOutputBytes: 0, outputScope: 'retained_head_tail_snapshot',
        error: null, snapshotMode: controlApplied ? 'operation' : 'current',
        sourceCommandMatches: operation.expectedSourceCommand === undefined ? null : operation.expectedSourceCommand === run.original.command } }
    effects.set(operation.operationId, outcome)
    return outcome
  }
  async function progress(plan: CalculationPlan, afterBytes = 0) {
    for (let attempt = 0; attempt < 1000; attempt++) {
      try { if ((await fs.promises.stat(plan.progress.reference)).size > afterBytes) return } catch { /* actual child has not published yet */ }
      await new Promise(resolve => setTimeout(resolve, 5))
    }
    assert.fail('actual cooperative fixture did not publish progress')
  }
  async function witness(run: ReturnType<typeof launch>, action: 'poll' | 'interrupt', operationId: string) {
    const target = run.original.target
    const request = { tool: 'rh_mission_calculation', arguments: { action, operation_id: operationId,
      execution_id: target.executionId, turn_id: target.turnId, item_id: target.itemId, process_id: target.processId, source_command: run.original.command } }
    await operations.begin(operationId, caller, request)
    const response = await f.owners.control(target, { action, operationId, custodyId: 'fixture-native-session',
      itemId: target.itemId, processId: target.processId, expectedSourceCommand: run.original.command })
    await operations.complete(operationId, caller, request, JSON.parse(JSON.stringify(response)))
    const original = await operations.read(operationId, caller)
    return { reference: { reference: 'participant-operation:' + encodeURIComponent(caller.executionId) + '#' + encodeURIComponent(operationId), identity: 'sha256:' + original.requestDigest },
      original, command: run.original, terminal: await f.store.readDemonstrationReceipt(sourceText, run.original, response) } satisfies CalculationDemonstrationWitness
  }
  return { f, sourceText, source, materialReadback, witnesses, makePlan, launch, progress, witness, interrupts: () => interrupts }
}

test('trial formatting preserves exact shell quoting, saved basis and invocation scope without registration', async t => {
  const f = await fixture(t)
  const program = "printf '%s\\n' \"$RH_CALCULATION_STATE\"\n"
  const sourceIdentity = 'sha256:' + createHash('sha256').update(program).digest('hex')
  const runToken = randomUUID()
  const metadata = { calculationId: 'pilot', runToken, sourceIdentity, parameters: { name: "a'b", scale: 1e-5 },
    inputs: [], progress: { identity: runToken, reference: path.join(f.workspace, 'progress') },
    stateReceiptPath: path.join(f.workspace, 'receipt'), resumeFrom: null, resumeMaterials: null }
  const request = { trialCommand: { program, metadata } }
  const expected = 'exec env RH_CALCULATION_STATE=' + shellQuote(canonicalFixture(metadata)) + ' /bin/sh -c ' + shellQuote(program)
  assert.deepEqual(await f.store.trial(request), { source_command: expected })
  const receipt = { schemaVersion: 'workstation_control.rh_calculation_state.v1', calculationId: 'pilot', runToken, sourceIdentity,
    parameters: metadata.parameters, inputs: [], revision: 1, disposition: 'saved', exitCode: 75,
    progress: { elapsedSeconds: 1e-5, completed: 2 }, continuation: 'Read checked prefix',
    files: [{ path: path.join(f.workspace, 'saved'), size: 1, identity: 'owned-by-workload' }],
    resumedFrom: null, resumedMaterials: null }
  const owner = 'prior-execution'
  const formatted = await f.store.trial({ trialResume: { executionId: owner, receipt } })
  const receiptDigest = 'sha256:' + createHash('sha256').update(canonicalFixture(receipt)).digest('hex')
  assert.deepEqual(formatted, { resumeFrom: { executionId: owner, calculationId: 'pilot', runToken, sourceIdentity,
    receiptDigest, files: receipt.files, progress: receipt.progress } })
  assert.notEqual(receiptDigest, 'sha256:' + createHash('sha256').update(JSON.stringify(receipt)).digest('hex'))
  const trialResume = { executionId: owner, receipt }
  for (const invalid of [{}, { ...request, trialResume }, { trialResume: { ...trialResume, extra: 1 } },
    { trialCommand: { ...request.trialCommand, program: program.trim() } },
    ...[{ launch: true }, { stateReceiptPath: 'relative' }, { stateReceiptPath: metadata.progress.reference },
      { resumeFrom: formatted.resumeFrom }, { parameters: { large: 'x'.repeat(65536) } },
      { inputs: [{}] }, { progress: null }, { runToken: 'long but has space' }].map(fields =>
      ({ trialCommand: { program, metadata: { ...metadata, ...fields } } })),
    ...[{ revision: 0 }, { files: [] }, { files: [{ ...receipt.files[0], path: 'relative' }] },
      { disposition: 'completed' }, { extra: true }, { continuation: '' }, { progress: [] },
      { continuation: 'x'.repeat(1048576) }].map(fields => ({ trialResume: { executionId: owner, receipt: { ...receipt, ...fields } } }))]) {
    await assert.rejects(f.store.trial(invalid), { code: 'calculation_trial_invalid' })
  }
  assert.deepEqual(f.calls, [])
  await assert.rejects(fs.promises.lstat(f.options.directory), { code: 'ENOENT' })
})

test('actual inline calculation binds qualified saved-work resumption and keeps its arithmetic through Host stopping', { skip: process.platform !== 'linux' }, async t => {
  const { f, sourceText, materialReadback, witnesses, makePlan, launch, progress, witness, interrupts } = await inlineLifecycle(t, cooperativeSource)
  const demoPlan = makePlan('demonstration-stopped')
  const demo = launch(demoPlan)
  await progress(demoPlan)
  witnesses.push(await witness(demo, 'interrupt', 'demonstrated-interrupt'))
  assert.equal(await demo.done, 75, demo.errors)
  const savedWitness = await witness(demo, 'poll', 'demonstrated-saved')
  witnesses.push(savedWitness)
  assert.equal(savedWitness.terminal?.receipt.disposition, 'saved')
  const savedBasis = calculationSavedBasis(savedWitness.terminal!.receipt, caller.executionId)
  assert.deepEqual(await f.store.trial({ trialResume: { executionId: caller.executionId, receipt: savedWitness.terminal!.receipt } }), { resumeFrom: savedBasis })
  const demoResumePlan = makePlan('demonstration-resumed', 600, savedBasis)
  const resumedDemo = launch(demoResumePlan)
  assert.equal(await resumedDemo.done, 0, resumedDemo.errors)
  witnesses.push(await witness(resumedDemo, 'poll', 'demonstrated-resumption'))
  assert.match(await fs.promises.readFile(demoResumePlan.progress.reference, 'utf8'), new RegExp('^resumed-through:' + savedBasis.progress.completed + '\\n'))
  const plan = makePlan('actual-registered', 900)
  assert.equal(verifyCalculationPlanSupport('rh', plan, materialReadback, witnesses).state, 'supported')
  const changedPackage = { ...plan, parameters: { ...plan.parameters,
    calculationPackage: { packageId: 'changed', identity: 'sha256:' + 'a'.repeat(64) } } }
  changedPackage.command = calculationInlineCommand(sourceText, changedPackage)
  assert.equal(verifyCalculationPlanSupport('rh', changedPackage, materialReadback, witnesses).evidence.reason, 'demonstration_calculation_package_changed')
  assert.equal(verifyCalculationPlanSupport('rh', { ...plan, command: 'python mutable.py ' + plan.runToken }, materialReadback, witnesses).state, 'unverified')
  const changedInput = { ...plan, inputs: [{ reference: 'capture-artifact:missing-input#0', identity: 'sha256:' + '0'.repeat(64) }] }
  changedInput.command = calculationInlineCommand(sourceText, changedInput)
  assert.equal(verifyCalculationPlanSupport('rh', changedInput, materialReadback, witnesses).state, 'unverified')
  // A fresh success of the same program does not demonstrate saved-work resume.
  const fresh = launch(makePlan('unrelated-fresh', 30))
  assert.equal(await fresh.done, 0, fresh.errors)
  const freshWitness = await witness(fresh, 'poll', 'unrelated-fresh-terminal')
  const unrelatedPlan = { ...plan, qualification: { ...plan.qualification, evidence: [witnesses[0]!.reference, witnesses[1]!.reference, freshWitness.reference] } }
  assert.equal(verifyCalculationPlanSupport('rh', unrelatedPlan, materialReadback, [witnesses[0]!, witnesses[1]!, freshWitness]).state, 'unverified')
  const registered = await f.store.register('actual-registration', caller, plan)
  assert.equal(registered.admission.state, 'supported')
  assert.equal(registered.plan.quotaPolicy, 'finish_local')
  const actual = launch(plan)
  await progress(plan)
  const running = await f.store.stop(caller.executionId, plan.calculationId, 'quota', undefined, true)
  assert.equal(running.state, 'continuing')
  assert.equal(running.target?.processId, String(actual.child.pid))
  await progress(plan, (await fs.promises.stat(plan.progress.reference)).size)
  assert.equal(interrupts(), 1, 'the only interrupt so far was the qualification demonstration')
  await f.store.stop(caller.executionId, plan.calculationId, 'account-switch')
  assert.equal(await actual.done, 75, actual.errors)
  const saved = await f.store.stop(caller.executionId, plan.calculationId, 'account-switch')
  assert.equal(saved.disposition, 'saved')
  assert.ok(Number(saved.receipt!.progress.completed) > 0 && Number(saved.receipt!.progress.completed) < 900)
  assert.equal((await f.store.continuation(caller.executionId, plan.calculationId)).state, 'saved')
  const successor = await f.addWorkspace('execution-successor')
  const basis = calculationSavedBasis(saved.receipt!, caller.executionId)
  const inaccessible = makePlan('predecessor-path-is-not-access', 900, basis, successor)
  await assert.rejects(f.store.register('inaccessible-resumption', successor, inaccessible), /resume_materials_required/)
  const prepared = await f.store.prepareDelivery('saved-delivery', successor, caller.executionId, plan.calculationId)
  assert.equal(prepared.resumeMaterials, null)
  const delivered = await f.store.runDelivery('deliver-saved-run', successor, prepared.deliveryId as string, prepared.revision as number, async () => false)
  assert.equal(delivered.state, 'completed')
  const localMaterials = delivered.resumeMaterials as NonNullable<CalculationPlan['resumeMaterials']>
  assert.deepEqual((delivered.source as {basis:unknown}).basis, basis)
  assert.equal(path.dirname(localMaterials.files[0]!.path), f.owners.workspaceRoot(successor))
  assert.notEqual(localMaterials.files[0]!.path, basis.files[0]!.path)
  const actualResume = makePlan('actual-resumed', 900, basis, successor, localMaterials)
  const resumedRegistration = await f.store.register('actual-resumption-registration', successor, actualResume)
  assert.equal(resumedRegistration.admission.state, 'supported')
  assert.equal(resumedRegistration.plan.quotaPolicy, 'finish_local')
  const final = launch(actualResume, successor)
  await progress(actualResume)
  const firstQuota = await f.store.stop(successor.executionId, actualResume.calculationId, 'first-quota-notice', undefined, true)
  assert.equal(firstQuota.state, 'continuing')
  assert.equal(firstQuota.target?.processId, String(final.child.pid))
  const bytesAtPause = (await fs.promises.stat(actualResume.progress.reference)).size
  const laterQuota = await f.store.stop(successor.executionId, actualResume.calculationId, 'later-quota-notice', undefined, true)
  assert.equal(laterQuota.target?.processId, firstQuota.target?.processId)
  assert.equal(await final.done, 0, final.errors)
  assert.ok((await fs.promises.stat(actualResume.progress.reference)).size > bytesAtPause,
    'the same local child advanced after the quota pause')
  const completed = await f.store.stop(successor.executionId, actualResume.calculationId, 'observe-natural-completion')
  assert.equal(completed.disposition, 'completed')
  const result = JSON.parse(await fs.promises.readFile(completed.files[0]!.path, 'utf8'))
  assert.equal(result.n, 900)
  assert.equal(result.sum, 900 * 899 / 2)
  assert.deepEqual(completed.receipt!.resumedFrom, basis)
  assert.deepEqual(completed.receipt!.resumedMaterials, localMaterials)
  assert.equal((await f.store.continuation(successor.executionId, actualResume.calculationId)).resume, null)
  assert.equal(interrupts(), 2, 'demonstration stop and registered stop only; completed work is not restarted')
})

function rangeStudy(entrypoint: string) {
  const discriminant = -100000003
  const range = { start: 1, stop: Math.floor(Math.sqrt(-discriminant / 3)) + 1, span: 127 }
  const parameters = { operation: 'range', range, options: { discriminant, modulus: 5, residue: 1 }, workers: 2 }
  // Keep a partially computed fresh run observable even on a fast guest.
  // The delay exercises the interruption path and has no bearing on the answer.
  const program = `exec /usr/bin/python3 -I -B - <<'PY'
import json, os, sys, time
sys.path.insert(0, ${JSON.stringify(path.dirname(entrypoint))})
from engineering.range import run
from engineering.range_example import forms
fresh = json.loads(os.environ["RH_CALCULATION_STATE"])["resumeFrom"] is None
def compute(lo, hi, options, inputs):
    if fresh and lo > 1:
        time.sleep(0.5)
    rows = forms(lo, hi, {"discriminant": options["discriminant"]}, inputs)
    return [row for row in rows if row[1] % options["modulus"] == options["residue"]]
raise SystemExit(run(compute))
PY`
  // Independently enumerate by signed middle coefficient, factoring ac
  // into divisor pairs. All integers in this finite comparison are safe.
  const gcd = (a: number, b: number): number => b === 0 ? a : gcd(b, a % b)
  const expected: number[][] = []
  for (let b = 1 - range.stop; b < range.stop; b++) {
    if ((b - 1) % 5 !== 0) continue
    const product = (b * b - discriminant) / 4
    if (!Number.isInteger(product)) continue
    for (let a = Math.max(1, Math.abs(b)); a * a <= product; a++) {
      if (product % a !== 0) continue
      const c = product / a
      if (b < 0 && (Math.abs(b) === a || a === c)) continue
      if (gcd(gcd(a, Math.abs(b)), c) === 1) expected.push([a, b, c])
    }
  }
  expected.sort((x, y) => x[0]! - y[0]! || x[1]! - y[1]!)
  assert.ok(expected.length > 0 && (range.stop - range.start) % range.span !== 0)
  const check = async (files: CalculationDisposition['files'], basis: NonNullable<CalculationPlan['resumeFrom']>) => {
    assert.equal(files.length, 1)
    const stream = await fs.promises.readFile(files[0]!.path, 'utf8')
    const prefix = await fs.promises.readFile(basis.files[0]!.path, 'utf8')
    assert.ok(stream.startsWith(prefix), 'resumption did not preserve the saved records')
    assert.equal(prefix.split('\n').length - 2, basis.progress.completed)
    const [header, ...records] = stream.trimEnd().split('\n')
    assert.deepEqual(JSON.parse(header!), { schema: 'mathematical_research.range.v1',
      calculationBinding: basis.progress.calculationBinding })
    const rows = records.map(row => JSON.parse(row)).sort((x, y) => Number(x[0]) - Number(y[0]))
    let index = 0, found = 0
    for (let lo = range.start; lo < range.stop; lo += range.span) {
      const hi = Math.min(lo + range.span, range.stop)
      const before = found
      while (found < expected.length && expected[found]![0]! < hi) found++
      assert.deepEqual(rows[index++], [String(lo), String(hi), expected.slice(before, found)],
        'incorrect reduced forms or interval boundary in [' + lo + ', ' + hi + ')')
    }
    assert.equal(index, rows.length)
    assert.equal(found, expected.length)
    return { response: createHash('sha256').update(JSON.stringify(rows)).digest('hex'), intervals: index, forms: found }
  }
  return { program, parameters, check }
}

async function exerciseInstalledCalculation(t: test.TestContext, name: 'level90' | 'range') {
  const selected = process.env.VM_RH_CALCULATION_ROOT
  const release = selected === undefined ? path.resolve(path.dirname(fileURLToPath(import.meta.url)), '../../../../..')
    : path.dirname(path.dirname(selected))
  if (selected !== undefined) assert.equal(selected, path.join(release, 'native', 'research-calculation'))
  const deployment = CalculationDeployment.selected(release)
  const tools = await deployment.tools()
  assert.equal(tools.state, 'installed', 'the staging Host must verify the installed manifest and every file')
  if (selected === undefined) assert.ok(tools.operations.every(row => row.backend === 'cpu' && row.version === path.basename(release)))
  // The range program uses the package alongside its advertised CPU entrypoint.
  const operation = tools.operations.find(op => op.backend === 'cpu' && (name === 'range' || op.id === name))
  assert.ok(operation && path.isAbsolute(operation.entrypoint))
  const study = name === 'range' ? rangeStudy(operation.entrypoint) : null
  const program = study?.program ?? 'exec /usr/bin/python3 -I -B ' + shellQuote(operation.entrypoint) + ' managed'
  const { f, source, witnesses, launch, witness, interrupts } = await inlineLifecycle(t, program, deployment)
  const center = { operation: 'level90', samples: 4096 }
  const parameters = { calculationPackage: tools.calculationPackage, ...(study?.parameters ?? center) }
  const makePlan = (suffix: string, resumeFrom: CalculationPlan['resumeFrom'] = null) => {
    const calculationId = name + '-' + suffix
    const plan: CalculationPlan = { ...f.plan,
      purpose: study ? 'Enumerate primitive reduced forms with b congruent to 1 modulo 5.'
        : 'Check the sampled level-90 center against its exact controls.',
      calculationId, runToken: randomUUID(), source, parameters, inputs: [], resumeFrom,
      progress: { reference: path.join(f.workspace, calculationId + '.progress.json'), identity: 'workstation_control.rh_calculation_progress.v1' },
      stateReceiptPath: path.join(f.workspace, calculationId + '.receipt.json'),
      qualification: { sourceIdentity: source.identity, evidence: witnesses.map(row => row.reference),
        stoppingMechanism: 'SIGINT to the managed group saves completed blocks.',
        resumptionMechanism: study ? 'Verify the original interval stream and compute only missing shards.'
          : 'Read the archive in the original saved basis.',
        repeatedWorkBound: study ? 'Drain one interval per worker and recheck the saved stream.'
          : 'Uncommitted blocks and the final center comparison.',
        compatibility: 'Same package, parameters and source.' },
      resume: { owner: 'current participant', instructions: 'Supply the original checkpoint and exact parameters.', needed: [] } }
    plan.command = calculationInlineCommand(program, plan)
    return plan
  }
  const awaitWork = async (plan: CalculationPlan, run: ReturnType<typeof launch>) => {
    const limit = Date.now() + (study ? 20_000 : 120_000)
    while (!run.exited && Date.now() < limit) {
      try {
        const sample = JSON.parse(await fs.promises.readFile(plan.progress.reference, 'utf8'))
        assert.equal(sample.schemaVersion, plan.progress.identity)
        assert.equal(sample.sourceIdentity, plan.source.identity)
        assert.equal(sample.calculationId, plan.calculationId)
        assert.equal(sample.runToken, plan.runToken)
        if ((!study || sample.unit === 'range_shards') && sample.completed > 0 && sample.completed < sample.total) return
      } catch (error) {
        if ((error as NodeJS.ErrnoException).code !== 'ENOENT') throw error
      }
      await new Promise(resolve => setTimeout(resolve, 10))
    }
    assert.fail('No partial ' + name + ' progress before interruption. Exit=' + run.exitCode + ' ' + run.errors)
  }
  const verifyFiles = async (files: CalculationDisposition['files']) => {
    for (const file of files) {
      assert.equal((await fs.promises.stat(file.path)).size, file.size)
      assert.equal('sha256:' + await fileDigest(file.path), file.identity)
    }
  }
  const checkedResult = async (files: CalculationDisposition['files'], basis: NonNullable<CalculationPlan['resumeFrom']>) => {
    await verifyFiles(files)
    if (study) return study.check(files, basis)
    const reportFile = files.find(file => path.basename(file.path) === 'report.json')
    assert.ok(reportFile)
    const report = JSON.parse(await fs.promises.readFile(reportFile.path, 'utf8'))
    assert.equal(report.schema, 'center-comparison.v1')
    assert.equal(report.profile, 'jet')
    assert.equal(report.generation.rows, center.samples)
    assert.ok(report.generation.resumed_blocks > 0)
    assert.equal(report.cases.length, 1)
    const result = report.cases[0]
    assert.ok(result.trials.length > 0)
    assert.match(result.input_sha256, /^[0-9a-f]{64}$/)
    assert.match(result.response_sha256, /^[0-9a-f]{64}$/)
    return { input: result.input_sha256, response: result.response_sha256, outer: result.outer }
  }
  // Establish the qualification from an actual controlled stop and resumption,
  // including the native command comparison and the retained operation evidence.
  const demoPlan = makePlan('demo')
  const demo = launch(demoPlan)
  await awaitWork(demoPlan, demo)
  witnesses.push(await witness(demo, 'interrupt', name + '-interrupt'))
  assert.equal(await demo.done, 75, demo.errors)
  const stopped = await witness(demo, 'poll', name + '-saved')
  witnesses.push(stopped)
  assert.equal(stopped.terminal?.receipt.disposition, 'saved')
  await verifyFiles(stopped.terminal!.files)
  const trial = await f.store.trial({ trialResume: { executionId: caller.executionId, receipt: stopped.terminal!.receipt } })
  assert.deepEqual(trial.resumeFrom, calculationSavedBasis(stopped.terminal!.receipt, caller.executionId))
  const resuming = makePlan('demo-resume', trial.resumeFrom as CalculationPlan['resumeFrom'])
  const formatted = await f.store.trial({ trialCommand: { program, metadata: { calculationId: resuming.calculationId,
    runToken: resuming.runToken, sourceIdentity: source.identity, inputs: resuming.inputs, parameters: resuming.parameters,
    progress: resuming.progress, stateReceiptPath: resuming.stateReceiptPath, resumeFrom: trial.resumeFrom, resumeMaterials: null } } })
  assert.equal(formatted.source_command, resuming.command)
  const replay = launch({ ...resuming, command: String(formatted.source_command) })
  assert.equal(await replay.done, 0, replay.errors)
  const verified = await witness(replay, 'poll', name + '-completed')
  witnesses.push(verified)
  assert.equal(verified.terminal?.receipt.disposition, 'completed')
  const expected = await checkedResult(verified.terminal!.files, resuming.resumeFrom!)

  const start = async (plan: CalculationPlan) => {
    const permit = await f.store.requestLaunch(randomUUID(), caller, plan)
    assert.equal(permit.status, 'launch_requested')
    assert.deepEqual(permit.managed_calculation_launch, { command: plan.command, cwd: plan.cwd,
      calculation_id: plan.calculationId, run_token: plan.runToken })
    assert.equal((await f.store.read(caller.executionId, plan.calculationId))?.admission.state, 'supported')
    return launch(plan)
  }
  const first = makePlan('registered')
  const running = await start(first)
  await awaitWork(first, running)
  const sample = (await f.store.inspect(caller.executionId, first.calculationId)).diagnostics!.progress
  assert.equal(sample.state, 'reported')
  assert.ok(Number(sample.completed) > 0 && Number(sample.ratePerSecond) > 0)
  await f.store.stop(caller.executionId, first.calculationId, 'stage-stop')
  assert.equal(await running.done, 75, running.errors)
  const saved = await f.store.stop(caller.executionId, first.calculationId, 'stage-stop')
  assert.equal(saved.disposition, 'saved')
  assert.equal(saved.receipt!.exitCode, 75)
  assert.equal(saved.files.length, 1)
  assert.equal(path.basename(saved.files[0]!.path), study ? 'ranges.jsonl' : 'checkpoint.tar')
  await verifyFiles(saved.files)
  const basis = calculationSavedBasis(saved.receipt!, caller.executionId)
  const continuation = await f.store.continuation(caller.executionId, first.calculationId)
  assert.deepEqual((continuation.resume as JsonObject).resumeFrom, basis)
  const changed = makePlan('mismatched', basis)
  changed.parameters = { ...parameters, calculationPackage: { ...tools.calculationPackage,
    identity: 'sha256:' + createHash('sha256').update('different package').digest('hex') } }
  changed.command = calculationInlineCommand(program, changed)
  await assert.rejects(f.store.requestLaunch('wrong-package', caller, changed), /calculation_package_changed/)
  assert.equal(await f.store.read(caller.executionId, changed.calculationId), null)
  const next = makePlan('resumed', basis)
  const final = await start(next)
  assert.equal(await final.done, 0, final.errors)
  const { calculation, diagnostics } = await f.store.inspect(caller.executionId, next.calculationId)
  assert.equal(diagnostics?.execution.result, 'completed')
  assert.equal(diagnostics?.progress.state, 'reported')
  assert.equal(diagnostics?.progress.completed, diagnostics?.progress.total)
  assert.ok(Number(diagnostics?.progress.initialCompleted) > 0)
  const terminal = calculation?.retainedTerminal
  assert.ok(terminal)
  assert.equal(terminal.receipt.exitCode, 0)
  assert.equal(terminal.receipt.progress.completed, terminal.receipt.progress.total)
  assert.deepEqual(terminal.receipt.resumedFrom, basis)
  assert.deepEqual(terminal.receipt.parameters, parameters)
  if (study) {
    assert.equal(diagnostics?.progress.initialCompleted, basis.progress.completed)
    assert.ok(Number(basis.progress.completed) < Number(basis.progress.total))
  }
  assert.deepEqual(await checkedResult(terminal.files, basis), expected)
  assert.equal(interrupts(), 2)
  t.diagnostic(JSON.stringify({ operation: name, package: tools.calculationPackage.identity,
    ...('intervals' in expected ? { intervals: expected.intervals, forms: expected.forms } : {}),
    interruptedAt: sample, resumed: diagnostics?.progress, verifiedResponse: expected.response }))
}

test('installed staging level90 calculation supports measured interruption, qualified automatic launch and exact saved resumption', {
  skip: process.env.VM_RH_TEST_INSTALLED_CALCULATION !== '1',
}, async t => exerciseInstalledCalculation(t, 'level90'))

test('installed staging range calculation qualifies and resumes a researcher-owned interval program', {
  skip: process.env.VM_RH_TEST_INSTALLED_CALCULATION !== '1', timeout: 60_000,
}, async t => exerciseInstalledCalculation(t, 'range'))

test('stoppedByServiceExit settles pre-crash failed_without_receipt and not_launched lost-session calculations while checking receipt absence on disk', async t => {
  const f = await fixture(t)
  const sha = (value: string | Buffer) => createHash('sha256').update(value).digest('hex')
  const regPath = (calculationId: string) => path.join(f.options.directory,
    sha(JSON.stringify(caller.executionId)), sha(JSON.stringify(calculationId)) + '.json')
  const ref: ParticipantRecoveryReference = { operationId: 'crash-child-op', requestDigest: sha('req'),
    evidence: { operationId: 'crash-child-op:evidence', handle: 'h', totalBytes: 256, payloadSha256: sha('ev') } }
  const checks: JsonObject[] = []
  f.owners.readLostCalculationProof = async record => matchLostCalculationProof(record, ref, { missionId: 'rh', checks })

  // 1) Pre-crash failed_without_receipt calculation: runs, exits 1 without receipt, then session is physically lost.
  const failedReg = await f.store.register('reg-pre-failed', caller, f.plan)
  f.launch()
  f.finish(1)
  const preObs = await f.store.stop(caller.executionId, f.plan.calculationId, 'pre-crash-pause')
  assert.equal(preObs.state, 'pending')
  assert.equal(preObs.reason, 'calculation_workload_receipt_or_material_missing')
  const failedRecord = (await f.store.read(caller.executionId, f.plan.calculationId))!
  assert.ok(failedRecord.target && failedRecord.observation)
  const failedRegSha = sha(await fs.promises.readFile(regPath(f.plan.calculationId)))

  // 2) Pre-crash not_launched calculation: registered in a held interval, observed not_launched before crash.
  const unlaunchedToken = randomUUID()
  const unlaunchedPlan: CalculationPlan = {
    ...f.plan, calculationId: 'calculation-unlaunched', runToken: unlaunchedToken,
    command: 'node calculation.cjs ' + unlaunchedToken,
    progress: { reference: path.join(f.workspace, 'unlaunched.progress'), identity: unlaunchedToken },
    stateReceiptPath: path.join(f.workspace, 'unlaunched.receipt.json'),
  }
  const origFind = f.owners.findOriginal
  f.owners.findOriginal = async () => ({ fresh: true, complete: true, matches: [],
    heldInterval: { custodyId: failedReg.launchScope.custodyId, afterCommandSequence: 0, throughCommandSequence: 0 } })
  await f.store.register('reg-pre-unlaunched', caller, unlaunchedPlan)
  const unlaunchedObs = await f.store.stop(caller.executionId, unlaunchedPlan.calculationId, 'pre-crash-pause')
  assert.equal(unlaunchedObs.state, 'not_launched')
  const unlaunchedRecord = (await f.store.read(caller.executionId, unlaunchedPlan.calculationId))!
  assert.equal(unlaunchedRecord.target, null)
  assert.equal(unlaunchedRecord.observation?.state, 'not_launched')
  const unlaunchedRegSha = sha(await fs.promises.readFile(regPath(unlaunchedPlan.calculationId)))
  f.owners.findOriginal = origFind

  const failedCheck: JsonObject = {
    calculation_id: failedRecord.plan.calculationId, execution_id: caller.executionId, participant_id: caller.participantId,
    native_thread_id: caller.nativeThreadId, workspace_root: f.workspace,
    registration_operation_id: failedRecord.registrationOperationId, registered_at: failedRecord.createdAt,
    source_identity: failedRecord.plan.source.identity, source_reference: failedRecord.plan.source.reference,
    receipt_path: failedRecord.plan.stateReceiptPath, plan_sha256: failedRecord.admission.planDigest,
    launch_scope: failedRecord.launchScope, registration_sha256: failedRegSha, registration: { sha256: failedRegSha },
    original_managed_terminal: null, original_native_target: failedRecord.target as unknown as JsonObject,
    original_native_observation: failedRecord.observation as unknown as JsonObject,
    outcome: 'failed_without_receipt_before_crash', receipt_absent: true, receipt_sha256: null,
  }
  const unlaunchedCheck: JsonObject = {
    calculation_id: unlaunchedRecord.plan.calculationId, execution_id: caller.executionId, participant_id: caller.participantId,
    native_thread_id: caller.nativeThreadId, workspace_root: f.workspace,
    registration_operation_id: unlaunchedRecord.registrationOperationId, registered_at: unlaunchedRecord.createdAt,
    source_identity: unlaunchedRecord.plan.source.identity, source_reference: unlaunchedRecord.plan.source.reference,
    receipt_path: unlaunchedRecord.plan.stateReceiptPath, plan_sha256: unlaunchedRecord.admission.planDigest,
    launch_scope: unlaunchedRecord.launchScope, registration_sha256: unlaunchedRegSha, registration: { sha256: unlaunchedRegSha },
    original_managed_terminal: null, original_native_target: null,
    original_native_observation: unlaunchedRecord.observation as unknown as JsonObject,
    outcome: 'not_launched_before_crash', receipt_absent: true, receipt_sha256: null,
  }
  checks.push(failedCheck, unlaunchedCheck)

  const lostClosed: ParticipantClosedNativeCustody = {
    executionId: caller.executionId, nativeThreadId: caller.nativeThreadId, custodyId: failedRecord.launchScope.custodyId,
    closedAt: new Date().toISOString(), finalCommandSequence: null, commands: [],
    lostSession: { basis: 'physical_process_exit', evidenceSha256: ref.evidence.payloadSha256 },
  }

  const settledFailed = await f.store.stop(caller.executionId, failedRecord.plan.calculationId, 'post-crash-pause', lostClosed)
  assert.equal(settledFailed.state, 'failed_without_receipt')
  assert.equal(settledFailed.reason, 'calculation_workload_receipt_or_material_missing')
  assert.deepEqual(settledFailed.target, failedRecord.target)
  assert.deepEqual(settledFailed.nativeOutcome, failedRecord.observation.nativeOutcome)
  assert.equal(settledFailed.settlement?.source, 'authenticated_stopped_service_recovery')
  assert.equal(settledFailed.settlement?.descendantStatus, 'settled')

  const settledUnlaunched = await f.store.stop(caller.executionId, unlaunchedRecord.plan.calculationId, 'post-crash-pause', lostClosed)
  assert.equal(settledUnlaunched.state, 'physically_closed')
  assert.equal(settledUnlaunched.reason, 'original_process_scope_closed_after_host_crash')
  assert.equal(settledUnlaunched.disposition, 'unresolved')
  assert.equal(settledUnlaunched.target, null)
  assert.equal(settledUnlaunched.nativeOutcome, null)
  assert.equal(settledUnlaunched.settlement?.source, 'authenticated_stopped_service_recovery')

  // reconcileClosedCustody and read-only inspectLostServiceCalculation agree.
  const reconciled = await f.store.reconcileClosedCustody(caller, lostClosed, [lostClosed], 'post-crash-pause', true)
  assert.equal(reconciled.status, 'ready')
  const inspectedFailed = await ParticipantCalculations.inspectLostServiceCalculation({
    directory: f.options.directory, missionId: 'rh', executionId: caller.executionId, participantId: caller.participantId,
    workspaceRoot: f.workspace, calculationId: failedRecord.plan.calculationId,
    readLostCalculationProof: f.owners.readLostCalculationProof!,
  })
  assert.deepEqual(inspectedFailed, settledFailed)
  const inspectedUnlaunched = await ParticipantCalculations.inspectLostServiceCalculation({
    directory: f.options.directory, missionId: 'rh', executionId: caller.executionId, participantId: caller.participantId,
    workspaceRoot: f.workspace, calculationId: unlaunchedRecord.plan.calculationId,
    readLostCalculationProof: f.owners.readLostCalculationProof!,
  })
  assert.deepEqual(inspectedUnlaunched, settledUnlaunched)

  // If the receipt path appears on disk, both pre-crash outcomes fail closed!
  await fs.promises.writeFile(failedRecord.plan.stateReceiptPath, '{}')
  const presentFailed = await f.store.stop(caller.executionId, failedRecord.plan.calculationId, 'post-crash-pause', lostClosed)
  assert.equal(presentFailed.state, 'pending')
  assert.equal(presentFailed.reason, 'physical_closure_receipt_present_or_unverified')
  assert.equal((await f.store.reconcileClosedCustody(caller, lostClosed, [lostClosed])).status, 'pending')
  await fs.promises.unlink(failedRecord.plan.stateReceiptPath)

  await fs.promises.writeFile(unlaunchedRecord.plan.stateReceiptPath, '{}')
  const presentUnlaunched = await f.store.stop(caller.executionId, unlaunchedRecord.plan.calculationId, 'post-crash-pause', lostClosed)
  assert.equal(presentUnlaunched.state, 'pending')
  assert.equal(presentUnlaunched.reason, 'physical_closure_receipt_present_or_unverified')
  await fs.promises.unlink(unlaunchedRecord.plan.stateReceiptPath)

  // Registration digest mismatch fails closed.
  checks[0] = { ...failedCheck, registration_sha256: '0'.repeat(64), registration: { sha256: '0'.repeat(64) } }
  const badDigest = await f.store.stop(caller.executionId, failedRecord.plan.calculationId, 'post-crash-pause', lostClosed)
  assert.equal(badDigest.state, 'pending')
  assert.equal(badDigest.reason, 'physical_closure_registration_changed')

  // 3) Pre-crash not_launched calculation with admission.state === 'unverified' settles cleanly.
  const unverifiedToken = randomUUID()
  const unverifiedPlan: CalculationPlan = {
    ...f.plan, calculationId: 'calculation-unverified-unlaunched', runToken: unverifiedToken,
    command: 'node calculation.cjs ' + unverifiedToken,
    progress: { reference: path.join(f.workspace, 'unverified.progress'), identity: unverifiedToken },
    stateReceiptPath: path.join(f.workspace, 'unverified.receipt.json'),
  }
  const origSupport = f.owners.readPlanSupport
  f.owners.readPlanSupport = async (_c, plan) => ({
    state: 'unverified', planDigest: calculationPlanDigest(plan),
    evidence: { reason: 'actual_demonstration_original_unavailable' },
  })
  f.owners.findOriginal = async () => ({ fresh: true, complete: true, matches: [],
    heldInterval: { custodyId: failedReg.launchScope.custodyId, afterCommandSequence: 0, throughCommandSequence: 0 } })
  await f.store.register('reg-pre-unverified', caller, unverifiedPlan)
  const unverifiedPreObs = await f.store.stop(caller.executionId, unverifiedPlan.calculationId, 'pre-crash-pause')
  assert.equal(unverifiedPreObs.state, 'not_launched')
  const unverifiedRecord = (await f.store.read(caller.executionId, unverifiedPlan.calculationId))!
  assert.equal(unverifiedRecord.admission.state, 'unverified')
  const unverifiedRegSha = sha(await fs.promises.readFile(regPath(unverifiedPlan.calculationId)))
  f.owners.readPlanSupport = origSupport
  f.owners.findOriginal = origFind

  checks.push({
    calculation_id: unverifiedRecord.plan.calculationId, execution_id: caller.executionId, participant_id: caller.participantId,
    native_thread_id: caller.nativeThreadId, workspace_root: f.workspace,
    registration_operation_id: unverifiedRecord.registrationOperationId, registered_at: unverifiedRecord.createdAt,
    source_identity: unverifiedRecord.plan.source.identity, source_reference: unverifiedRecord.plan.source.reference,
    receipt_path: unverifiedRecord.plan.stateReceiptPath, plan_sha256: unverifiedRecord.admission.planDigest,
    launch_scope: unverifiedRecord.launchScope, registration_sha256: unverifiedRegSha, registration: { sha256: unverifiedRegSha },
    original_managed_terminal: null, original_native_target: null,
    original_native_observation: unverifiedRecord.observation as unknown as JsonObject,
    outcome: 'not_launched_before_crash', receipt_absent: true, receipt_sha256: null,
  })
  const settledUnverified = await f.store.stop(caller.executionId, unverifiedRecord.plan.calculationId, 'post-crash-pause', lostClosed)
  assert.equal(settledUnverified.state, 'physically_closed')
  assert.equal(settledUnverified.disposition, 'unresolved')
  assert.equal(settledUnverified.target, null)
  assert.equal(settledUnverified.nativeOutcome, null)
  const inspectedUnverified = await ParticipantCalculations.inspectLostServiceCalculation({
    directory: f.options.directory, missionId: 'rh', executionId: caller.executionId, participantId: caller.participantId,
    workspaceRoot: f.workspace, calculationId: unverifiedRecord.plan.calculationId,
    readLostCalculationProof: f.owners.readLostCalculationProof!,
  })
  assert.deepEqual(inspectedUnverified, settledUnverified)
})

test('reconcileClosedCustody settles retainedTerminal calculation for physically lost closed custody while failing closed on mismatches or missing files', async t => {
  const f = await fixture(t)
  const sha = (value: string | Buffer) => createHash('sha256').update(value).digest('hex')
  const regPath = path.join(f.options.directory,
    sha(JSON.stringify(caller.executionId)), sha(JSON.stringify(f.plan.calculationId)) + '.json')

  const reg = await f.store.register('reg-lost-retained', caller, f.plan)
  f.launch()
  f.finish(0)
  await f.receipt('completed', 1)
  const preStop = await f.store.stop(caller.executionId, f.plan.calculationId, 'pre-outage-pause')
  assert.equal(preStop.state, 'stopped')
  assert.equal(preStop.disposition, 'completed')
  assert.equal(preStop.settlement?.source, 'original_native_command_owner')
  assert.equal(preStop.settlement?.descendantStatus, 'settled')

  const lostClosed: ParticipantClosedNativeCustody = {
    executionId: caller.executionId, nativeThreadId: caller.nativeThreadId, custodyId: reg.launchScope.custodyId,
    closedAt: new Date().toISOString(), finalCommandSequence: null, commands: [],
    lostSession: { basis: 'physical_process_exit', evidenceSha256: sha('lost-scope') },
  }

  // 1) Positive: retained terminal calculation in a physically lost closed custody settles and re-verifies receipt + files on disk.
  const settled = await f.store.reconcileClosedCustody(caller, lostClosed, [lostClosed], 'post-outage-pause')
  assert.equal(settled.status, 'ready')
  const settledOutcomes = settled.calculations as JsonObject[]
  assert.equal(settledOutcomes.length, 1)
  assert.equal(settledOutcomes[0]!.calculation_id, f.plan.calculationId)
  assert.equal(settledOutcomes[0]!.state, 'stopped')
  assert.equal(settledOutcomes[0]!.disposition, 'completed')
  assert.equal(settledOutcomes[0]!.reason, 'closed_native_terminal_workload_state_retained')

  // 2) Negative: non-lostSession closed custody with empty commands stays pending.
  const nonLostClosed: ParticipantClosedNativeCustody = {
    executionId: caller.executionId, nativeThreadId: caller.nativeThreadId, custodyId: reg.launchScope.custodyId,
    closedAt: new Date().toISOString(), finalCommandSequence: 0, commands: [],
  }
  const nonLostResult = await f.store.reconcileClosedCustody(caller, nonLostClosed, [nonLostClosed], 'post-outage-pause')
  assert.equal(nonLostResult.status, 'pending')
  const nonLostOutcomes = nonLostResult.calculations as JsonObject[]
  assert.equal(nonLostOutcomes[0]!.state, 'pending')
  assert.equal(nonLostOutcomes[0]!.reason, 'closed_calculation_material_not_reconciled')

  // 3) Negative: mismatched launchScope.custodyId stays pending.
  const originalJson = await fs.promises.readFile(regPath, 'utf8')
  const wrongScope = JSON.parse(originalJson) as Record<string, unknown>
  wrongScope.launchScope = { custodyId: 'different-native-session', afterCommandSequence: 0 }
  await fs.promises.writeFile(regPath, JSON.stringify(wrongScope), { mode: 0o600 })
  const wrongScopeResult = await f.store.reconcileClosedCustody(caller, lostClosed, [lostClosed], 'post-outage-pause')
  assert.equal(wrongScopeResult.status, 'pending')
  const wrongScopeOutcomes = wrongScopeResult.calculations as JsonObject[]
  assert.equal(wrongScopeOutcomes[0]!.state, 'pending')
  assert.equal(wrongScopeOutcomes[0]!.reason, 'closed_calculation_material_not_reconciled')

  // 4) Negative: mismatched exitCode stays pending.
  const wrongExit = JSON.parse(originalJson) as { observation: { nativeOutcome: { result: { exitCode: number } } } }
  wrongExit.observation.nativeOutcome.result.exitCode = 1
  await fs.promises.writeFile(regPath, JSON.stringify(wrongExit), { mode: 0o600 })
  const wrongExitResult = await f.store.reconcileClosedCustody(caller, lostClosed, [lostClosed], 'post-outage-pause')
  assert.equal(wrongExitResult.status, 'pending')
  const wrongExitOutcomes = wrongExitResult.calculations as JsonObject[]
  assert.equal(wrongExitOutcomes[0]!.state, 'pending')
  assert.equal(wrongExitOutcomes[0]!.reason, 'closed_calculation_material_not_reconciled')

  await fs.promises.writeFile(regPath, originalJson, { mode: 0o600 })

  // 5) Negative: missing receipt on disk degrades via unavailableTerminal instead of falsely claiming stopped.
  const receiptBackup = f.plan.stateReceiptPath + '.bak'
  await fs.promises.rename(f.plan.stateReceiptPath, receiptBackup)
  const missingReceiptNoPause = await f.store.reconcileClosedCustody(caller, lostClosed, [lostClosed])
  assert.equal(missingReceiptNoPause.status, 'pending')
  const missingReceiptNoPauseOutcomes = missingReceiptNoPause.calculations as JsonObject[]
  assert.equal(missingReceiptNoPauseOutcomes[0]!.state, 'pending')
  assert.equal(missingReceiptNoPauseOutcomes[0]!.disposition, 'unresolved')
  assert.equal(missingReceiptNoPauseOutcomes[0]!.reason, 'calculation_workload_receipt_or_material_missing')

  const missingReceiptWithPause = await f.store.reconcileClosedCustody(caller, lostClosed, [lostClosed], 'post-outage-pause')
  assert.equal(missingReceiptWithPause.status, 'ready')
  const missingReceiptWithPauseOutcomes = missingReceiptWithPause.calculations as JsonObject[]
  assert.equal(missingReceiptWithPauseOutcomes[0]!.state, 'historical_terminal')
  assert.equal(missingReceiptWithPauseOutcomes[0]!.disposition, 'unresolved')
  assert.equal(missingReceiptWithPauseOutcomes[0]!.reason, 'historical_terminal_material_unavailable')
  assert.equal(missingReceiptWithPauseOutcomes[0]!.materialIssue, 'calculation_workload_receipt_or_material_missing')
  await fs.promises.rename(receiptBackup, f.plan.stateReceiptPath)

  // 6) Negative: missing saved material file on disk also degrades via unavailableTerminal instead of falsely claiming stopped.
  await fs.promises.unlink(path.join(f.workspace, 'state.json'))
  const missingFileNoPause = await f.store.reconcileClosedCustody(caller, lostClosed, [lostClosed])
  assert.equal(missingFileNoPause.status, 'pending')
  const missingFileNoPauseOutcomes = missingFileNoPause.calculations as JsonObject[]
  assert.equal(missingFileNoPauseOutcomes[0]!.state, 'pending')
  assert.equal(missingFileNoPauseOutcomes[0]!.disposition, 'unresolved')
  assert.equal(missingFileNoPauseOutcomes[0]!.reason, 'calculation_workload_receipt_or_material_missing')

  const missingFileWithPause = await f.store.reconcileClosedCustody(caller, lostClosed, [lostClosed], 'post-outage-pause')
  assert.equal(missingFileWithPause.status, 'ready')
  const missingFileWithPauseOutcomes = missingFileWithPause.calculations as JsonObject[]
  assert.equal(missingFileWithPauseOutcomes[0]!.state, 'historical_terminal')
  assert.equal(missingFileWithPauseOutcomes[0]!.disposition, 'unresolved')
  assert.equal(missingFileWithPauseOutcomes[0]!.reason, 'historical_terminal_material_unavailable')
  assert.equal(missingFileWithPauseOutcomes[0]!.materialIssue, 'calculation_workload_receipt_or_material_missing')
})

test('receipts over 64 KiB succeed while calculation plan descriptors over 64 KiB remain rejected', async t => {
  const f = await fixture(t)
  await f.store.register('reg-large-receipt', caller, f.plan)
  f.launch()
  f.finish(0)
  const files: Array<{ path: string; size: number; identity: string }> = []
  const payload = '{"ok":true}\n'
  const payloadIdentity = 'sha256:' + createHash('sha256').update(payload).digest('hex')
  for (let i = 0; i < 480; i++) {
    const filename = path.join(f.workspace, `batch-output-record-${String(i).padStart(4, '0')}.json`)
    await fs.promises.writeFile(filename, payload, { mode: 0o600 })
    files.push({ path: filename, size: Buffer.byteLength(payload), identity: payloadIdentity })
  }
  const receiptJson = JSON.stringify({
    schemaVersion: 'workstation_control.rh_calculation_state.v1',
    calculationId: f.plan.calculationId,
    runToken: f.plan.runToken,
    sourceIdentity: f.plan.source.identity,
    parameters: f.plan.parameters,
    inputs: f.plan.inputs,
    revision: 1,
    disposition: 'completed',
    exitCode: 0,
    progress: { completed: files.length, total: files.length },
    files,
    continuation: null,
    resumedFrom: null,
    resumedMaterials: null,
  })
  assert.ok(Buffer.byteLength(receiptJson) > 64 * 1024, 'fixture receipt must exceed 64 KiB')
  await fs.promises.writeFile(f.plan.stateReceiptPath, receiptJson, { mode: 0o600 })

  const stopped = await f.store.stop(caller.executionId, f.plan.calculationId, 'pause-large-receipt')
  assert.equal(stopped.state, 'stopped')
  assert.equal(stopped.disposition, 'completed')
  assert.equal(stopped.files.length, files.length)
  assert.equal(stopped.receipt?.files.length, files.length)

  assert.throws(
    () => parseCalculationPlan({ ...f.plan, purpose: 'x'.repeat(65 * 1024) }),
    /calculation_descriptor_too_large_use_material_references/,
  )
})

test('stoppedByServiceExit settles completed_by_verified_receipt_before_crash after verifying receipt on disk and rejects tampering', async t => {
  const f = await fixture(t)
  const sha = (value: string | Buffer) => createHash('sha256').update(value).digest('hex')
  const regPath = path.join(f.options.directory,
    sha(JSON.stringify(caller.executionId)), sha(JSON.stringify(f.plan.calculationId)) + '.json')
  const ref: ParticipantRecoveryReference = { operationId: 'crash-child-op', requestDigest: sha('req'),
    evidence: { operationId: 'crash-child-op:evidence', handle: 'h', totalBytes: 256, payloadSha256: sha('ev') } }
  const checks: JsonObject[] = []
  f.owners.readLostCalculationProof = async record => matchLostCalculationProof(record, ref, { missionId: 'rh', checks })

  await f.store.register('reg-pre-completed-oversized', caller, f.plan)
  f.launch()
  f.finish(0)
  const files: Array<{ path: string; size: number; identity: string }> = []
  const filePins: Array<{ path: string; bytes: number; sha256: string }> = []
  const payload = '{"unit":1}\n'
  const payloadSha = sha(payload)
  for (let i = 0; i < 480; i++) {
    const filename = path.join(f.workspace, `verified-output-${String(i).padStart(4, '0')}.json`)
    await fs.promises.writeFile(filename, payload, { mode: 0o600 })
    files.push({ path: filename, size: Buffer.byteLength(payload), identity: 'sha256:' + payloadSha })
    filePins.push({ path: filename, bytes: Buffer.byteLength(payload), sha256: payloadSha })
  }
  const receiptBody = {
    schemaVersion: 'workstation_control.rh_calculation_state.v1',
    calculationId: f.plan.calculationId,
    runToken: f.plan.runToken,
    sourceIdentity: f.plan.source.identity,
    parameters: f.plan.parameters,
    inputs: f.plan.inputs,
    revision: 1,
    disposition: 'completed',
    exitCode: 0,
    progress: { completed: files.length, total: files.length },
    files,
    continuation: null,
    resumedFrom: null,
    resumedMaterials: null,
  }
  const receiptBytes = Buffer.from(JSON.stringify(receiptBody), 'utf8')
  assert.ok(receiptBytes.length > 64 * 1024)
  await fs.promises.writeFile(f.plan.stateReceiptPath, receiptBytes, { mode: 0o600 })

  // Trigger authentic pre-crash calculation_metadata_file_invalid via temporary hardlink (nlink === 2),
  // matching the exact stored observation left when the old 64 KiB limit rejected the receipt.
  const tempHardlink = f.plan.stateReceiptPath + '.nlink'
  await fs.promises.link(f.plan.stateReceiptPath, tempHardlink)
  const preObs = await f.store.stop(caller.executionId, f.plan.calculationId, 'pre-crash-pause')
  await fs.promises.unlink(tempHardlink)
  assert.equal(preObs.state, 'pending')
  assert.equal(preObs.reason, 'calculation_metadata_file_invalid')
  assert.equal(preObs.disposition, 'unresolved')
  assert.equal(preObs.receipt, null)
  assert.equal(preObs.settlement?.descendantStatus, 'settled')

  const record = (await f.store.read(caller.executionId, f.plan.calculationId))!
  assert.ok(record.target && record.observation && record.retainedTerminal === null)
  const regSha = sha(await fs.promises.readFile(regPath))
  const receiptSha = sha(receiptBytes)
  const completedCheck: JsonObject = {
    calculation_id: record.plan.calculationId, execution_id: caller.executionId, participant_id: caller.participantId,
    native_thread_id: caller.nativeThreadId, workspace_root: f.workspace,
    registration_operation_id: record.registrationOperationId, registered_at: record.createdAt,
    source_identity: record.plan.source.identity, source_reference: record.plan.source.reference,
    receipt_path: record.plan.stateReceiptPath, plan_sha256: record.admission.planDigest,
    launch_scope: record.launchScope, registration_sha256: regSha, registration: { sha256: regSha },
    original_managed_terminal: null, original_native_target: record.target as unknown as JsonObject,
    original_native_observation: record.observation as unknown as JsonObject,
    outcome: 'completed_by_verified_receipt_before_crash',
    receipt: { path: record.plan.stateReceiptPath, bytes: receiptBytes.length, sha256: receiptSha },
    receipt_sha256: receiptSha, receipt_exit_code: 0,
    completed_units: files.length, total_units: files.length, files: filePins,
  }
  checks.push(completedCheck)

  const lostClosed: ParticipantClosedNativeCustody = {
    executionId: caller.executionId, nativeThreadId: caller.nativeThreadId, custodyId: record.launchScope.custodyId,
    closedAt: new Date().toISOString(), finalCommandSequence: null, commands: [],
    lostSession: { basis: 'physical_process_exit', evidenceSha256: ref.evidence.payloadSha256 },
  }

  // Positive: stop, reconcileClosedCustody, and inspectLostServiceCalculation all settle cleanly.
  const settled = await f.store.stop(caller.executionId, record.plan.calculationId, 'post-crash-pause', lostClosed)
  assert.equal(settled.state, 'physically_closed')
  assert.equal(settled.reason, 'original_process_scope_closed_after_host_crash')
  assert.equal(settled.disposition, 'completed')
  assert.deepEqual(settled.target, record.target)
  assert.deepEqual(settled.nativeOutcome, record.observation.nativeOutcome)
  assert.equal(settled.settlement?.source, 'authenticated_stopped_service_recovery')
  assert.equal(settled.settlement?.descendantStatus, 'settled')
  assert.equal((settled.settlement?.workload as JsonObject).outcome, 'completed_by_verified_receipt_before_crash')

  const reconciled = await f.store.reconcileClosedCustody(caller, lostClosed, [lostClosed], 'post-crash-pause', true)
  assert.equal(reconciled.status, 'ready')
  const inspected = await ParticipantCalculations.inspectLostServiceCalculation({
    directory: f.options.directory, missionId: 'rh', executionId: caller.executionId, participantId: caller.participantId,
    workspaceRoot: f.workspace, calculationId: record.plan.calculationId,
    readLostCalculationProof: f.owners.readLostCalculationProof!,
  })
  assert.deepEqual(inspected, settled)

  // Negative 1: tampered receipt bytes on disk fail closed.
  await fs.promises.writeFile(f.plan.stateReceiptPath, Buffer.concat([receiptBytes, Buffer.from(' ')]), { mode: 0o600 })
  const badBytes = await f.store.stop(caller.executionId, record.plan.calculationId, 'post-crash-pause', lostClosed)
  assert.equal(badBytes.state, 'pending')
  assert.equal(badBytes.reason, 'physical_closure_receipt_unverified')
  assert.equal((await f.store.reconcileClosedCustody(caller, lostClosed, [lostClosed])).status, 'pending')
  await fs.promises.writeFile(f.plan.stateReceiptPath, receiptBytes, { mode: 0o600 })

  // Negative 2: receipt sha256 mismatch (same length, different byte) fails closed.
  const sameLen = Buffer.from(receiptBytes)
  const idx = sameLen.indexOf('"revision":1')
  assert.ok(idx >= 0)
  sameLen[idx + '"revision":'.length] = '2'.charCodeAt(0)
  await fs.promises.writeFile(f.plan.stateReceiptPath, sameLen, { mode: 0o600 })
  const badSha = await f.store.stop(caller.executionId, record.plan.calculationId, 'post-crash-pause', lostClosed)
  assert.equal(badSha.state, 'pending')
  assert.equal(badSha.reason, 'physical_closure_receipt_unverified')
  await fs.promises.writeFile(f.plan.stateReceiptPath, receiptBytes, { mode: 0o600 })

  // Negative 3: missing output file listed in receipt fails closed.
  const firstOutput = files[0]!.path
  await fs.promises.unlink(firstOutput)
  const missingOut = await f.store.stop(caller.executionId, record.plan.calculationId, 'post-crash-pause', lostClosed)
  assert.equal(missingOut.state, 'pending')
  assert.equal(missingOut.reason, 'physical_closure_receipt_unverified')
  await fs.promises.writeFile(firstOutput, payload, { mode: 0o600 })

  // Negative 4: receipt with non-zero exitCode fails closed even if proof sha/bytes match the tampered file.
  const badExitBytes = Buffer.from(JSON.stringify({ ...receiptBody, exitCode: 1 }), 'utf8')
  const badExitSha = sha(badExitBytes)
  await fs.promises.writeFile(f.plan.stateReceiptPath, badExitBytes, { mode: 0o600 })
  const origReader = f.owners.readLostCalculationProof
  f.owners.readLostCalculationProof = async () => ({
    calculationId: record.plan.calculationId, custodyId: record.launchScope.custodyId,
    registrationSha256: regSha, recoveryEvidenceSha256: ref.evidence.payloadSha256,
    operationId: ref.operationId, files: filePins, completedUnits: files.length, totalUnits: files.length,
    outcome: 'completed_by_verified_receipt_before_crash',
    receipt: { path: record.plan.stateReceiptPath, bytes: badExitBytes.length, sha256: badExitSha },
  })
  const badExit = await f.store.stop(caller.executionId, record.plan.calculationId, 'post-crash-pause', lostClosed)
  assert.equal(badExit.state, 'pending')
  assert.equal(badExit.reason, 'physical_closure_receipt_unverified')
  f.owners.readLostCalculationProof = origReader
  await fs.promises.writeFile(f.plan.stateReceiptPath, receiptBytes, { mode: 0o600 })

  // Negative 5: symlinked receipt fails closed.
  const movedReceipt = f.plan.stateReceiptPath + '.moved'
  await fs.promises.rename(f.plan.stateReceiptPath, movedReceipt)
  await fs.promises.symlink(movedReceipt, f.plan.stateReceiptPath)
  const symlinked = await f.store.stop(caller.executionId, record.plan.calculationId, 'post-crash-pause', lostClosed)
  assert.equal(symlinked.state, 'pending')
  assert.equal(symlinked.reason, 'physical_closure_receipt_unverified')
  await fs.promises.unlink(f.plan.stateReceiptPath)
  await fs.promises.rename(movedReceipt, f.plan.stateReceiptPath)
})

test('receipt accepts workspace-internal hardlinks on saved calculation files and rejects external hardlinks and symlinks', async t => {
  const f = await fixture(t)
  await f.store.register('reg-hardlinks', caller, f.plan)
  f.launch()
  f.finish(0)
  await f.receipt('completed')
  const savedFile = path.join(f.workspace, 'state.json')
  const internalAlias = path.join(f.workspace, 'nested', 'state-hardlink.json')
  await fs.promises.mkdir(path.dirname(internalAlias), { recursive: true })
  await fs.promises.link(savedFile, internalAlias)
  assert.equal((await fs.promises.stat(savedFile)).nlink, 2)

  // 1) Workspace-internal hardlink passes receipt verification!
  const internalOk = await f.store.stop(caller.executionId, f.plan.calculationId, 'pause-internal-hardlink')
  assert.equal(internalOk.state, 'stopped')
  assert.equal(internalOk.disposition, 'completed')
  assert.equal(internalOk.files.length, 1)

  // 2) External hardlink outside workspace fails closed with calculation_saved_file_unavailable!
  const f2 = await fixture(t)
  await f2.store.register('reg-external-hardlink', caller, f2.plan)
  f2.launch()
  f2.finish(0)
  await f2.receipt('completed')
  const savedFile2 = path.join(f2.workspace, 'state.json')
  const externalAlias = path.join(path.dirname(f2.workspace), 'external-hardlink.json')
  await fs.promises.link(savedFile2, externalAlias)
  t.after(() => fs.promises.unlink(externalAlias).catch(() => undefined))
  assert.equal((await fs.promises.stat(savedFile2)).nlink, 2)
  const externalDenied = await f2.store.stop(caller.executionId, f2.plan.calculationId, 'pause-external-hardlink')
  assert.equal(externalDenied.state, 'pending')
  assert.equal(externalDenied.reason, 'calculation_saved_file_unavailable')

  // 3) Symlink inside workspace fails closed!
  const f3 = await fixture(t)
  await f3.store.register('reg-symlink', caller, f3.plan)
  f3.launch()
  f3.finish(0)
  await f3.receipt('completed')
  const savedFile3 = path.join(f3.workspace, 'state.json')
  const movedTarget = path.join(f3.workspace, 'state-real.json')
  await fs.promises.rename(savedFile3, movedTarget)
  await fs.promises.symlink(movedTarget, savedFile3)
  const symlinkDenied = await f3.store.stop(caller.executionId, f3.plan.calculationId, 'pause-symlink')
  assert.equal(symlinkDenied.state, 'pending')
  assert.equal(symlinkDenied.reason, 'calculation_saved_file_outside_workspace')
})

test('isFailedCalculationWithoutReceipt and inspectFailedRegistration allow missing receipt subdirectories inside canonical workspace while rejecting unsafe ancestors', async t => {
  const setupFailed = async (relativeSegments: string[]) => {
    const f = await fixture(t)
    const stateReceiptPath = path.join(f.workspace, ...relativeSegments)
    f.plan.stateReceiptPath = stateReceiptPath
    const registered = await f.store.register('reg-missing-parent', caller, f.plan)
    assert.equal(registered.plan.quotaPolicy, 'finish_local')
    f.launch()
    f.finish(1)
    const command: ParticipantClosedNativeCustody['commands'][number] = {
      turnId: f.target.turnId, itemId: f.target.itemId, processId: f.target.processId,
      status: 'failed', exitCode: 1, descendantStatus: 'settled',
    }
    const { closed, execution } = closedStop(f, 1, [command])
    execution.workspaceRoot = f.workspace
    execution.closedNativeCustodies = {}
    const state = {
      executionId: caller.executionId, threadId: caller.nativeThreadId, freshness: 'fresh',
      commandCoverage: 'connection_lifetime', control: { held: true, custodyId: closed.custodyId, admittedTools: 0 },
      commands: [command],
    }
    const boundary = { readManagedParticipantState: async () => state } as unknown as ParticipantNativeExecution
    const maintenance: Array<Pick<ParticipantPause, 'operation_id' | 'reason'>> = [
      { operation_id: 'maintenance-hold', reason: 'maintenance' },
    ]
    const stop = createParticipantCalculationStop(
      { lookupExecution: () => execution, boundaryForExecution: () => boundary },
      f.store,
      () => maintenance,
    )
    const observed = await f.store.stop(caller.executionId, f.plan.calculationId, 'maintenance-hold')
    assert.equal(observed.state, 'pending')
    assert.equal(observed.reason, 'calculation_workload_receipt_or_material_missing')
    const record = (await f.store.read(caller.executionId, f.plan.calculationId))!
    const original = record.observation!
    const report = { ...original, calculation_id: record.plan.calculationId }
    return { f, record, original, report, closed, execution, stop, stateReceiptPath }
  }

  // 1. Immediate receipt parent directory was never created (1 level missing).
  {
    const s = await setupFailed(['records', 'receipt.json'])
    assert.equal(await isFailedCalculationWithoutReceipt(s.record, s.original, s.closed), true)
    const archived = await inspectFailedRegistration(s.record.missionId, s.execution, [s.closed], s.record, s.report)
    assert.equal(archived.absent_receipt_path, s.stateReceiptPath)
    const parked = await s.stop(caller.executionId, 'maintenance-hold')
    assert.equal(parked.status, 'ready')
    assert.equal((parked.calculations as CalculationDisposition[])[0]!.state, 'failed_without_receipt')
  }

  // 2. Deeply nested missing receipt subdirectories inside a valid canonical workspaceRoot
  //    (both with zero existing subdirs and with a partial canonical prefix created).
  {
    const s = await setupFailed(['managed-four-coordinate-v1', 'records', 'deep', 'receipt.json'])
    assert.equal(await isFailedCalculationWithoutReceipt(s.record, s.original, s.closed), true)
    const archived = await inspectFailedRegistration(s.record.missionId, s.execution, [s.closed], s.record, s.report)
    assert.equal(archived.absent_receipt_path, s.stateReceiptPath)
    const parked = await s.stop(caller.executionId, 'maintenance-hold')
    assert.equal(parked.status, 'ready')
    assert.equal((parked.calculations as CalculationDisposition[])[0]!.state, 'failed_without_receipt')

    // Partial existing real prefix directory with deeper missing subdir still proves absence.
    await fs.promises.mkdir(path.join(s.f.workspace, 'managed-four-coordinate-v1'), { mode: 0o700 })
    assert.equal(await isFailedCalculationWithoutReceipt(s.record, s.original, s.closed), true)
    const archivedPartial = await inspectFailedRegistration(s.record.missionId, s.execution, [s.closed], s.record, s.report)
    assert.equal(archivedPartial.absent_receipt_path, s.stateReceiptPath)
  }

  // 3. Existing symlink ancestor inside workspaceRoot (to an existing dir, a nested dir, or dangling) fails closed.
  {
    const s = await setupFailed(['managed', 'records', 'receipt.json'])
    const externalDir = path.join(s.f.root, 'external-dir')
    await fs.promises.mkdir(externalDir, { mode: 0o700 })
    const linkPath = path.join(s.f.workspace, 'managed')

    // Symlink ancestor to an existing external directory without the missing subdir.
    await fs.promises.symlink(externalDir, linkPath)
    assert.equal(await isFailedCalculationWithoutReceipt(s.record, s.original, s.closed), false)
    await assert.rejects(inspectFailedRegistration(s.record.missionId, s.execution, [s.closed], s.record, s.report), /unconfirmed/)
    assert.equal((await s.stop(caller.executionId, 'maintenance-hold')).status, 'pending')

    // Symlink ancestor to an existing external directory where the immediate parent exists via the symlink.
    await fs.promises.mkdir(path.join(externalDir, 'records'), { mode: 0o700 })
    assert.equal(await isFailedCalculationWithoutReceipt(s.record, s.original, s.closed), false)
    await assert.rejects(inspectFailedRegistration(s.record.missionId, s.execution, [s.closed], s.record, s.report), /unconfirmed/)

    // Dangling symlink ancestor inside workspaceRoot.
    await fs.promises.unlink(linkPath)
    await fs.promises.symlink(path.join(s.f.root, 'dangling-target'), linkPath)
    assert.equal(await isFailedCalculationWithoutReceipt(s.record, s.original, s.closed), false)
    await assert.rejects(inspectFailedRegistration(s.record.missionId, s.execution, [s.closed], s.record, s.report), /unconfirmed/)
  }

  // 4. Non-directory file blocking a parent segment (both direct parent and intermediate ancestor) fails closed.
  {
    const sDirect = await setupFailed(['records', 'receipt.json'])
    await fs.promises.writeFile(path.join(sDirect.f.workspace, 'records'), 'not-a-directory', { mode: 0o600 })
    assert.equal(await isFailedCalculationWithoutReceipt(sDirect.record, sDirect.original, sDirect.closed), false)
    await assert.rejects(inspectFailedRegistration(sDirect.record.missionId, sDirect.execution, [sDirect.closed], sDirect.record, sDirect.report), /unconfirmed/)
    assert.equal((await sDirect.stop(caller.executionId, 'maintenance-hold')).status, 'pending')

    const sMid = await setupFailed(['managed', 'records', 'receipt.json'])
    await fs.promises.writeFile(path.join(sMid.f.workspace, 'managed'), 'not-a-directory', { mode: 0o600 })
    assert.equal(await isFailedCalculationWithoutReceipt(sMid.record, sMid.original, sMid.closed), false)
    await assert.rejects(inspectFailedRegistration(sMid.record.missionId, sMid.execution, [sMid.closed], sMid.record, sMid.report), /unconfirmed/)
  }

  // 5. Missing workspaceRoot itself fails closed.
  {
    const s = await setupFailed(['records', 'receipt.json'])
    await fs.promises.rm(s.f.workspace, { recursive: true, force: true })
    assert.equal(await isFailedCalculationWithoutReceipt(s.record, s.original, s.closed), false)
    await assert.rejects(inspectFailedRegistration(s.record.missionId, s.execution, [s.closed], s.record, s.report), /unconfirmed/)
    assert.equal((await s.stop(caller.executionId, 'maintenance-hold')).status, 'pending')
  }

  // 6. Existing receipt file (or dangling symlink at the receipt path) fails closed.
  {
    const s = await setupFailed(['records', 'receipt.json'])
    await fs.promises.mkdir(path.dirname(s.stateReceiptPath), { recursive: true, mode: 0o700 })
    await s.f.receipt('saved')
    await fs.promises.unlink(path.join(s.f.workspace, 'state.json'))
    assert.equal(await isFailedCalculationWithoutReceipt(s.record, s.original, s.closed), false)
    await assert.rejects(inspectFailedRegistration(s.record.missionId, s.execution, [s.closed], s.record, s.report), /unconfirmed/)
    assert.equal((await s.stop(caller.executionId, 'maintenance-hold')).status, 'pending')

    await fs.promises.unlink(s.stateReceiptPath)
    await fs.promises.symlink(path.join(s.f.root, 'dangling-receipt'), s.stateReceiptPath)
    assert.equal(await isFailedCalculationWithoutReceipt(s.record, s.original, s.closed), false)
    await assert.rejects(inspectFailedRegistration(s.record.missionId, s.execution, [s.closed], s.record, s.report), /unconfirmed/)
  }
})

import assert from 'node:assert/strict'
import { createHash, randomUUID } from 'node:crypto'
import fs from 'node:fs/promises'
import os from 'node:os'
import path from 'node:path'
import test from 'node:test'

import { ParticipantCalculations, calculationPlanDigest, type CalculationOwners, type CalculationPlan,
  type CalculationStateReceipt } from './participant-calculations.js'

async function batchCalculation(t: test.TestContext) {
  const root = await fs.mkdtemp(path.join(os.tmpdir(), 'calculation-material-history-'))
  t.after(() => fs.rm(root, { recursive: true, force: true }))
  const workspace = path.join(root, 'workspace')
  await fs.mkdir(workspace, { mode: 0o700 })
  const caller = { participantId: 'researcher', executionId: 'execution', nativeThreadId: 'thread' }
  const target = { ...caller, turnId: 'turn', itemId: 'item', processId: 'process' }
  const custodyId = 'original-session'
  const runToken = randomUUID()
  const plan: CalculationPlan = {
    calculationId: 'batch', runToken, purpose: 'Sum one input batch',
    command: 'work ' + runToken, cwd: workspace, source: { reference: 'batch-program', identity: 'v1' },
    parameters: { count: 2 }, inputs: [], progress: { reference: 'progress', identity: runToken },
    stop: { action: 'interrupt' },
    qualification: { sourceIdentity: 'v1', evidence: [{ reference: 'staging-fixture', identity: 'original' }],
      stoppingMechanism: 'Stop at batch boundary', resumptionMechanism: 'Read saved subtotal',
      repeatedWorkBound: 'One batch', compatibility: 'Identical inputs and program' },
    stateReceiptPath: path.join(workspace, 'receipt.json'),
    resume: { owner: 'researcher', instructions: 'Continue at saved offset', needed: [] },
  }
  let launched = false
  let exitCode: number | null = null
  let interrupts = 0
  const owners: CalculationOwners = {
    authorizeRegistration: async () => {}, admissionHeld: async () => true,
    workspaceRoot: () => workspace,
    readPlanSupport: async (_caller, plan) => ({ state: 'supported', planDigest: calculationPlanDigest(plan), evidence: { fixture: true } }),
    captureLaunchScope: async () => ({ custodyId, afterCommandSequence: 0 }),
    findOriginal: async () => ({ fresh: true, complete: true,
      matches: launched ? [{ target, command: plan.command, sourceCommandMatches: true, cwd: workspace }] : [] }),
    publishRegistration: async (_caller, _action, publish) => publish(),
    authorizeDelivery: async () => assert.fail('unexpected delivery'),
    publishDelivery: async () => assert.fail('unexpected publication'),
    control: async (actual, op) => {
      assert.deepEqual(actual, target)
      assert.ok(op.action === 'interrupt' || op.action === 'poll')
      const controlApplied = op.action === 'interrupt'
      if (controlApplied) { interrupts++; exitCode = 75 }
      return { executionId: caller.executionId, custodyId, operationId: op.operationId,
        state: 'completed', reason: null, result: {
          itemId: target.itemId, turnId: target.turnId, processId: target.processId, sourceCommandMatches: true,
          exited: exitCode !== null, exitCode, controlApplied, snapshotMode: controlApplied ? 'operation' : 'current',
          descendantStatus: 'settled', error: null, output: '', totalOutputBytes: 0, omittedOutputBytes: 0,
          outputScope: 'retained_head_tail_snapshot',
        } }
    },
  }
  const store = new ParticipantCalculations({ directory: path.join(root, 'custody'), missionId: 'bsd', owners })
  await store.register('register-original', caller, plan)
  launched = true
  const spool = path.join(workspace, 'intermediate')
  await fs.mkdir(spool)
  const output = path.join(spool, 'subtotal')
  async function writeReceipt(disposition: 'saved' | 'completed') {
    const bytes = Buffer.from('17')
    await fs.writeFile(output, bytes, { mode: 0o600 })
    const receipt: CalculationStateReceipt = { schemaVersion: 'workstation_control.rh_calculation_state.v1',
      calculationId: plan.calculationId, runToken: plan.runToken, sourceIdentity: plan.source.identity,
      parameters: plan.parameters, inputs: plan.inputs, revision: 1, disposition,
      exitCode: disposition === 'saved' ? 75 : 0, progress: { rows: 2 },
      files: [{ path: output, size: bytes.length, identity: 'sha256:' + createHash('sha256').update(bytes).digest('hex') }],
      continuation: disposition === 'saved' ? 'Continue at row 2' : null, resumedFrom: null, resumedMaterials: null }
    await fs.writeFile(plan.stateReceiptPath, JSON.stringify(receipt))
    return receipt
  }
  return { store, caller, target, output, plan, writeReceipt, complete: () => { exitCode = 0 },
    interrupts: () => interrupts, stop: (op: string) => store.stop(caller.executionId, plan.calculationId, op),
    read: () => store.read(caller.executionId, plan.calculationId),
    continuation: () => store.continuation(caller.executionId, plan.calculationId) }
}

test('an applied maintenance stop whose checkpoint was never verified cannot use a later absence as evidence of a saved checkpoint', async t => {
  const job = await batchCalculation(t)
  job.store.options.owners.readHistoricalMaterial = async () => assert.fail('a requested fresh checkpoint cannot use retirement evidence')
  const first = await job.stop('first-maintenance')
  assert.equal(first.state, 'pending')
  assert.equal(first.nativeOutcome?.result?.exitCode, 75)
  assert.equal(first.settlement?.descendantStatus, 'settled')
  assert.equal((await job.read())?.retainedTerminal, null)

  const repeated = await job.stop('second-maintenance')
  assert.equal(repeated.state, 'pending')
  assert.equal(repeated.receipt, null)
  assert.equal((await job.continuation()).state, 'pending')
  assert.equal(job.interrupts(), 1)
})

for (const disposition of ['saved', 'completed'] as const) {
  test(`a later maintenance pause distinguishes a historical ${disposition} receipt from the missing original payload`, async t => {
    const job = await batchCalculation(t)
    const receipt = await job.writeReceipt(disposition)
    if (disposition === 'completed') job.complete()
    const first = await job.stop('first-maintenance')
    assert.equal(first.state, 'stopped')
    assert.equal(first.disposition, disposition)
    assert.deepEqual(first.receipt, receipt)
    assert.equal((await job.continuation()).state, disposition)
    const retained = (await job.read())?.retainedTerminal
    assert.ok(retained)
    assert.deepEqual(retained.receipt, receipt)
    assert.equal(retained.files[0].path, job.output)

    await fs.unlink(job.output)
    if (disposition === 'saved') {
      const currentPause = await job.stop('first-maintenance')
      assert.equal(currentPause.state, 'pending')
      assert.equal(currentPause.receipt, null)
      assert.deepEqual((await job.read())?.retainedTerminal, retained)
    }
    const later = await job.stop('next-maintenance')
    assert.equal(later.state, 'historical_terminal')
    assert.equal(later.reason, 'historical_terminal_material_unavailable')
    assert.equal(later.disposition, 'unresolved')
    assert.equal(later.receipt, null)
    assert.deepEqual(later.files, [])
    assert.match(later.materialIssue ?? '', /ENOENT|missing/i)
    assert.deepEqual(later.nativeOutcome, first.nativeOutcome)
    assert.deepEqual(later.settlement, first.settlement)
    const readback = await job.continuation()
    assert.equal(readback.state, 'historical_material_unavailable')
    assert.equal(readback.exitCode, receipt.exitCode)
    assert.equal(readback.archivedDisposition, disposition)
    assert.equal(readback.resume, null)
    assert.deepEqual((await job.read())?.retainedTerminal, retained)

    const repeated = await job.stop('next-maintenance')
    assert.equal(repeated.state, 'historical_terminal')
    assert.deepEqual(repeated.nativeOutcome, first.nativeOutcome)
    assert.equal(job.interrupts(), disposition === 'saved' ? 1 : 0)
  })
}

test('a naturally exited command without a previously verified result stays pending during later maintenance', async t => {
  const job = await batchCalculation(t)
  job.complete()
  const receipt = await job.writeReceipt('completed')
  await fs.unlink(receipt.files[0].path)
  for (const operation of ['first-maintenance', 'next-maintenance']) {
    const observation = await job.stop(operation)
    assert.equal(observation.state, 'pending')
    assert.equal(observation.nativeOutcome?.result?.exitCode, 0)
    assert.equal(observation.settlement?.descendantStatus, 'settled')
    assert.equal(observation.receipt, null)
  }
  assert.equal((await job.read())?.retainedTerminal, null)
  const readback = await job.continuation()
  assert.equal(readback.state, 'exited_without_verified_result')
  assert.equal(readback.disposition, 'unresolved')
  assert.equal(readback.exitCode, 0)
  assert.equal(readback.reason, 'calculation_workload_receipt_or_material_missing')
  assert.equal(readback.resume, null)
  assert.equal(job.interrupts(), 0)
})

test('the owner can verify original pinned files again when their unchanged containing directory returns', async t => {
  const job = await batchCalculation(t)
  await job.writeReceipt('saved')
  const first = await job.stop('save-checkpoint')
  assert.equal(first.disposition, 'saved')
  const directory = path.dirname(job.output)
  const moved = directory + '-moved'
  await fs.rename(directory, moved)
  assert.equal((await job.stop('later-maintenance')).state, 'historical_terminal')
  await fs.rename(moved, directory)
  assert.equal((await job.continuation()).state, 'saved')
  const actual = await job.stop('later-maintenance')
  assert.equal(actual.state, 'stopped')
  assert.equal(actual.disposition, 'saved')
  assert.deepEqual(actual.files, first.files)
  assert.deepEqual(actual.receipt, first.receipt)
  assert.equal((await job.continuation()).state, 'saved')
  assert.equal(job.interrupts(), 1)
})

test('a separately attested retirement preserves the exact failed read while allowing a hash-verified result to return', async t => {
  const job = await batchCalculation(t)
  job.complete()
  const receipt = await job.writeReceipt('completed')
  const originalBytes = await fs.readFile(job.output)
  await fs.unlink(job.output)
  const first = await job.stop('initial-read')
  assert.equal(first.state, 'pending')
  assert.equal(first.nativeOutcome?.result?.exitCode, 0)
  const original = await job.read()
  assert.ok(original)
  assert.equal(original.retainedTerminal, null)
  assert.equal(original.stop, null)
  let attestations = 0
  job.store.options.owners.readHistoricalMaterial = async record => {
    assert.deepEqual(record, original)
    attestations++
    return { ...first, state: 'historical_terminal', reason: 'historical_terminal_material_unavailable',
      materialIssue: first.reason }
  }
  const archived = await job.continuation()
  assert.equal(archived.state, 'historical_material_unavailable')
  assert.equal(archived.archivedDisposition, null)
  assert.equal(archived.exitCode, 0)
  assert.equal(archived.resume, null)
  assert.deepEqual(archived.originalTarget, job.target)
  assert.deepEqual(archived.nativeOutcome, first.nativeOutcome)
  assert.equal((await job.stop('later-maintenance')).state, 'historical_terminal')

  // Equal length at the original path does not establish the result's contents.
  await fs.writeFile(job.output, '18')
  assert.equal((await job.continuation()).state, 'historical_material_unavailable')
  await fs.writeFile(job.output, originalBytes)
  // A receipt for a different run is a binding problem rather than absent material.
  await fs.writeFile(job.plan.stateReceiptPath, JSON.stringify({ ...receipt, runToken: 'wrong' }))
  const mismatch = await job.stop('later-maintenance')
  assert.equal(mismatch.state, 'pending')
  assert.equal(mismatch.reason, 'calculation_state_receipt_binding_invalid')
  const unverified = await job.continuation()
  assert.equal(unverified.state, 'exited_without_verified_result')
  assert.equal(unverified.disposition, 'unresolved')
  assert.equal(unverified.reason, mismatch.reason)
  assert.equal(unverified.resume, null)

  await fs.writeFile(job.plan.stateReceiptPath, JSON.stringify(receipt))
  const restored = await job.stop('later-maintenance')
  assert.equal(restored.state, 'stopped')
  assert.equal(restored.disposition, 'completed')
  assert.deepEqual(restored.receipt, receipt)
  assert.equal(restored.files[0].identity, receipt.files[0].identity)
  assert.equal((await job.continuation()).state, 'completed')
  assert.equal(job.interrupts(), 0)
  assert.ok(attestations > 0)
  assert.deepEqual(await job.read(), original)
})

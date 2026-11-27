import assert from 'node:assert/strict'
import { createHash, randomUUID } from 'node:crypto'
import fs from 'node:fs/promises'
import path from 'node:path'
import type { JsonObject } from './mission-bridge.js'
import { calculationPlanDigest, ParticipantCalculations, type CalculationPlan, type CalculationRecord } from './participant-calculations.js'
import type { ParticipantMissionHost } from './participant-host.js'
import { createParticipantCalculationStop } from './participant-runtime.js'
import type { ParticipantClosedNativeCustody, ParticipantRecoveryReference, ParticipantStateStore } from './participant-state.js'
import { matchLostCalculationProof } from './participant-stopped-calculation.js'

const sha = (value: string | Buffer) => createHash('sha256').update(value).digest('hex')
const operationId = 'crash-reconciliation-fixture'
const evidenceDigest = sha('authenticated historical calculation checks in fixture')
const ref: ParticipantRecoveryReference = { operationId, requestDigest: sha('crash request'),
  evidence: { operationId, handle: 'crash-evidence', totalBytes: 512, payloadSha256: evidenceDigest } }

export function interruptedCalculationsFixture() {
  const checks: JsonObject[] = []
  let collection: ParticipantCalculations
  let sourceSession = 'lost-original-session'
  let registering = false
  let makeProofAvailable = true
  function install(host: ParticipantMissionHost, directory: string) {
    collection = new ParticipantCalculations({ directory: path.join(directory, 'registered-calculations'), missionId: 'mission', owners: {
      async authorizeRegistration() {}, async authorizeDelivery() {}, async admissionHeld() { return true },
      async publishRegistration(_caller, _action, publish) { await publish() },
      async publishDelivery(_caller, _execution, publish) { await publish() },
      workspaceRoot: caller => host.lookupExecution(caller.executionId)!.workspaceRoot,
      async captureLaunchScope() { return { custodyId: sourceSession, afterCommandSequence: 17 } },
      async findOriginal() { return { fresh: true, complete: registering, matches: [] } },
      async readPlanSupport(_caller, plan) { return { state: 'supported', planDigest: calculationPlanDigest(plan), evidence: { fixture: true } } },
      async control() { throw new Error('no original native command handle exists') },
      async readLostCalculationProof(record) {
        if (!makeProofAvailable || record.launchScope.custodyId !== 'lost-original-session') return null
        return matchLostCalculationProof(record, ref, { missionId: 'mission', checks })
      },
    } })
    return createParticipantCalculationStop(host, collection)
  }
  async function register(executionId: string, participantId: string, nativeThreadId: string, workspace: string, id: string) {
    const runToken = randomUUID()
    const plan: CalculationPlan = { calculationId: id, runToken, purpose: 'Test independent retained workload evidence', cwd: workspace,
      command: 'node counter.js ' + runToken, source: { reference: path.join(workspace, 'counter.js'), identity: 'counter-v1' },
      parameters: { total: 64214 }, inputs: [], progress: { reference: path.join(workspace, id + '.progress'), identity: runToken },
      stateReceiptPath: path.join(workspace, id + '.receipt'), stop: { action: 'interrupt' },
      qualification: { sourceIdentity: 'counter-v1', evidence: [{ reference: 'prior-demo', identity: 'counter-v1' }],
        stoppingMechanism: 'publish last batch', resumptionMechanism: 'read progress and continue', repeatedWorkBound: 'one batch',
        compatibility: 'unchanged source and parameters' },
      resume: { owner: 'researcher', instructions: 'check archived state before reuse', needed: [] } }
    registering = true
    try { return await collection.register('register-' + id, { executionId, participantId, nativeThreadId }, plan) }
    finally { registering = false }
  }
  async function pin(file: string, content: string) {
    await fs.writeFile(file, content, { mode: 0o600 })
    const bytes = await fs.readFile(file)
    return { path: file, sha256: sha(bytes), bytes: bytes.length }
  }
  function registrationPath(record: CalculationRecord) {
    return path.join(collection.options.directory, sha(JSON.stringify(record.registeredBy.executionId)),
      sha(JSON.stringify(record.plan.calculationId)) + '.json')
  }
  async function archive(record: CalculationRecord, complete: boolean) {
    const filename = registrationPath(record)
    const registrationSha = sha(await fs.readFile(filename))
    const { plan, registeredBy } = record
    const completed = complete ? 64214 : 14981
    const progress = await pin(plan.progress.reference, completed + '/64214')
    const files = [await pin(path.join(record.workspaceRoot, plan.calculationId + '.results'), 'saved batch ' + completed)]
    const receipt = complete ? await pin(plan.stateReceiptPath, '{"completed":64214,"exitCode":0}') : null
    const check = { calculation_id: plan.calculationId, execution_id: registeredBy.executionId, participant_id: registeredBy.participantId,
      native_thread_id: registeredBy.nativeThreadId, workspace_root: record.workspaceRoot,
      registration_operation_id: record.registrationOperationId, registered_at: record.createdAt, source_identity: plan.source.identity,
      source_reference: plan.source.reference, receipt_path: plan.stateReceiptPath, plan_sha256: record.admission.planDigest,
      launch_scope: record.launchScope, original_managed_terminal: null, original_native_target: null, original_native_observation: null,
      registration: { path: filename, sha256: registrationSha }, registration_sha256: registrationSha,
      completed_units: completed, total_units: 64214, files, outcome: complete ? 'completed_by_receipt' : 'interrupted_with_partial_files',
      receipt, receipt_sha256: receipt?.sha256 ?? null, receipt_exit_code: complete ? 0 : null,
      progress, progress_sha256: progress.sha256 }
    checks.push(check)
    return check
  }
  async function exercise(host: ParticipantMissionHost, store: ParticipantStateStore) {
    const execution = host.lookupExecution('root')!
    const { executionId, participantId, nativeThreadId, workspaceRoot } = execution
    assert.ok(nativeThreadId && execution.nativeCustodyId && execution.nativeCustodyId !== sourceSession)
    const closed: ParticipantClosedNativeCustody = { nativeThreadId, executionId, custodyId: sourceSession, closedAt: new Date().toISOString(),
      commands: [], finalCommandSequence: null, lostSession: { basis: 'physical_process_exit', evidenceSha256: evidenceDigest } }
    await store.update(s => { const member = s.executions[executionId]!
      member.closedNativeCustodies = { ...member.closedNativeCustodies, [sourceSession]: closed } })
    const records = []
    for (const id of ['03', '04', '05']) {
      const record = await register(executionId, participantId, nativeThreadId, workspaceRoot, id)
      await archive(record, id !== '05')
      records.push(record)
    }
    const stoppedInventory = (id: string) => ParticipantCalculations.listStoppedForExecution(collection.options.directory, 'mission', id)
    assert.deepEqual((await stoppedInventory(executionId)).sort((a, b) => a.plan.calculationId.localeCompare(b.plan.calculationId)), records)
    const unregistered = 'unregistered-execution'
    const unrelatedPath = path.join(collection.options.directory, sha(JSON.stringify(unregistered)))
    assert.deepEqual(await stoppedInventory(unregistered), [])
    await assert.rejects(fs.lstat(unrelatedPath), { code: 'ENOENT' })
    const emptyFolder = await fs.mkdtemp(path.join(workspaceRoot, 'empty-inventory-'))
    await fs.symlink(emptyFolder, unrelatedPath, 'dir')
    await assert.rejects(stoppedInventory(unregistered), /calculation_execution_directory_invalid/)
    await fs.unlink(unrelatedPath)
    const caller = { executionId, participantId, nativeThreadId }
    const cold = () => collection.reconcileClosedCustody(caller, closed, [closed])
    makeProofAvailable = false
    assert.equal((await cold()).status, 'pending')
    assert.equal((await host.pause('operator_stop', 'unknown-original')).status, 'pending')
    assert.equal((await host.prepareResume()).status, 'pending')
    makeProofAvailable = true
    assert.equal((await cold()).status, 'ready')
    assert.equal((await host.pause('operator_stop', 'verified-original')).status, 'stopped')
    assert.equal((await host.prepareResume()).status, 'ready')
    for (const record of records) {
      const id = record.plan.calculationId
      const outcome = await collection.stop(executionId, id, 'repeat-verified-pause', closed)
      assert.equal(outcome.state, 'physically_closed')
      assert.equal(outcome.disposition, id === '05' ? 'unresolved' : 'completed')
      assert.equal(outcome.target, null); assert.equal(outcome.nativeOutcome, null); assert.equal(outcome.receipt, null)
      const continuation = await collection.continuation(executionId, id)
      assert.equal(continuation.state, id === '05' ? 'interrupted' : 'completed')
      assert.equal(continuation.originalTarget, null); assert.equal(continuation.resume, null)
      const historical = (continuation.historical_evidence as JsonObject).workload as JsonObject
      assert.equal(historical.operationId, operationId); assert.equal(historical.recoveryEvidenceSha256, evidenceDigest)
      assert.equal(historical.completedUnits, id === '05' ? 14981 : 64214)
      assert.equal(historical.outcome, id === '05' ? 'interrupted_with_partial_files' : 'completed_by_receipt')
      const readOnly = { directory: collection.options.directory, missionId: record.missionId, executionId, participantId, workspaceRoot,
        calculationId: id, readLostCalculationProof: collection.options.owners.readLostCalculationProof! }
      const filename = registrationPath(record)
      const before = await fs.readFile(filename)
      assert.deepEqual(await ParticipantCalculations.inspectLostServiceCalculation(readOnly), outcome)
      assert.equal(await ParticipantCalculations.inspectLostServiceCalculation({ ...readOnly, participantId: 'unrelated-participant' }), null)
      assert.deepEqual(await fs.readFile(filename), before)
      assert.deepEqual(await collection.read(executionId, id), record)
    }
    const [original] = records
    const first = checks[0]!
    checks[0] = { ...first, source_identity: 'another-source' }
    await assert.rejects(() => cold(), /registration_changed/)
    checks[0] = { ...first, registration_sha256: '0'.repeat(64), registration: { sha256: '0'.repeat(64) } }
    assert.equal((await cold()).status, 'pending', 'the actual private registration bytes must match')
    checks[0] = first
    assert.equal((await fs.stat(original!.plan.stateReceiptPath)).isFile(), true)
    await assert.rejects(fs.access(records[2]!.plan.stateReceiptPath), { code: 'ENOENT' })

    sourceSession = execution.nativeCustodyId
    const later = await register(executionId, participantId, nativeThreadId, workspaceRoot, '06')
    assert.equal(matchLostCalculationProof(later, ref, {missionId:'mission',checks}), null)
    assert.equal((await collection.stop(executionId, '06', 'unresolved-current')).state, 'pending')
    assert.equal((await host.pause('operator_stop', 'unresolved-current')).status, 'pending')
    assert.equal((await host.prepareResume()).status, 'pending')
  }
  return { install, exercise }
}

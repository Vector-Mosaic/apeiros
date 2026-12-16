import assert from 'node:assert/strict'
import { execFileSync, spawn, spawnSync, type ChildProcessWithoutNullStreams } from 'node:child_process'
import { createHash, randomUUID } from 'node:crypto'
import { once } from 'node:events'
import fs from 'node:fs'
import os from 'node:os'
import path from 'node:path'
import test from 'node:test'
import { fileURLToPath } from 'node:url'

import type { ManagedParticipantCommandOutcome, ManagedParticipantRequest } from '../../../packages/codex-thread-core/dist/index.js'
import { missionPermissionProfileId, RELEASE_CODEX_CLI_RELATIVE_PATH } from './config.js'
import type { JsonObject, ParticipantBinding } from './mission-bridge.js'
import { ParticipantCalculations, calculationPlanDigest, type CalculationOwners, type CalculationPlan, type CalculationRecord } from './participant-calculations.js'
import { verifyClosedRetiredPreflight } from './participant-stopped-former.js'
import { verifyStoppedCrashScope } from './participant-stopped-crash.js'
import { writeCrashMaintenanceFixture } from './participant-stopped-crash-observations.fixture.js'
import { ParticipantCommunications, participantDigest, participantEffectiveInputOutcome,
  type ParticipantCommunication, type ParticipantCommunicationOwners } from './participant-communications.js'
import { ParticipantControl, readStoppedParticipantControl } from './participant-control.js'
import { ParticipantDirectionCustody } from './participant-directions.js'
import { checkCrashPendingDirections } from './participant-stopped-directions.js'
import { rebindParticipantInstructions, resolveParticipantInstructions } from './participant-instructions.js'
import { ParticipantOperationCustody, ParticipantResultCustody } from './participant-results.js'
import { ParticipantStateStore, participantRequestBindingMetadata, isCollectionSettled,
  type ParticipantClosedNativeCustody, type ParticipantExecutionRecord, type ParticipantCodeModeCollection } from './participant-state.js'
import { applyStoppedParticipantRecovery, inspectStoppedParticipantRecovery, latestLostSessionCustody, priorCalculationReports,
  readStoppedParticipantRecovery, role1GoalCorrection, validateParticipantRecoveryReferences, verifyMaintenanceFamilyBefore,
  verifyStoppedClosedCustody,
  type MaintenanceObligations, type StoppedParticipantRecoveryRequest, type RebootedParkedRecoveryRequest } from './participant-stopped-recovery.js'

const rootLane = { skip: process.platform !== 'linux' || process.geteuid?.() !== 0
  ? 'Stopped-recovery evidence is root sealed; this module runs in the staging root fixture lane.' : false }
const hash = (value: string | Buffer): string => createHash('sha256').update(value).digest('hex')
const inputId = 'feedface-8c9a-42a6-b1dc-782dfcb0b137'
const outputId = 'feedface-2e9e-4855-b1bf-ebdb583c39ee'
const unstartedId = 'c226-unstarted-execution'
const inputThread = 'feedface-f20f-704b-8f4e-edc225725627'
const outputThread = 'feedface-7e58-7af8-a847-ed1d2fc56dc6'
const outputTurn = 'feedface-cf10-790c-92f5-d79bb40f792a'
const outputCall = 'call_cace63ee502e43f0b4d85df6f2e06823'
const outputItem = 'ctco_01a19eac-50ad-7ce1-a19a-4b031b875240'
const pauseId = 'feedface-f582-460a-a4c0-a470e95cf2a2'
const release = '0000000000000000000000000000000000000000'
const incarnation = 'feedface-af0d-4e71-a297-31f9d3168863'
const asObject = (value: unknown): JsonObject => value as JsonObject

function binding(execution: ParticipantExecutionRecord): ParticipantBinding {
  assert.notEqual(execution.nativeThreadId, null)
  return { participantId: execution.participantId, executionId: execution.executionId,
    nativeThreadId: execution.nativeThreadId! }
}

function execution(root: string, id: string, thread: string | null, custody: string | null): ParticipantExecutionRecord {
  const workspaceRoot = path.join(root, 'workspaces', id)
  const request: ManagedParticipantRequest = { executionId: id, mode: 'goal',
    objective: 'Keep the exact conditional scientific question and its unfinished reasoning.',
    developerInstructions: 'Preserve current authority, evidence and unresolved assumptions.',
    // Deliberately noncanonical object order, including nested fields. Original
    // operation custody canonicalizes JSON; split-store requests retain order.
    dynamicTools: [{ type: 'function', name: 'fixture_scientific_read', description: 'Read exact retained mathematics.',
      inputSchema: { type: 'object', properties: { zeta: { description: 'Exact target', type: 'string' },
        alpha: { description: 'Retained cut', type: 'integer' } }, required: ['zeta', 'alpha'], additionalProperties: false } }],
    selectedCapabilities: { browser: null, mcpServers: [{ enabledTools: ['read_exact', 'inspect'], id: 'fixture-owner' }],
      apps: [], localRoots: [{ location: { type: 'environment', path: path.join(root, 'capabilities'), environmentId: 'local' },
        kind: 'skill', id: 'fixture-mathematical-reading' }] },
    environments: [{ environmentId: 'local', cwd: workspaceRoot }] }
  return { participantId: `participant-${id}`, executionId: id, nativeThreadId: thread, nativeCustodyId: custody,
    nativeCodeModeCollections: {}, closedNativeCustodies: {}, launchId: `launch-${id}`, dispatchId: `dispatch-${id}`,
    responsibilityId: 'mission-rh.role1', assignmentId: `assignment-${id}`, role: 'researcher', workspaceRoot,
    phase: thread ? 'suspending' : 'dispatch_authorized', request, originalOperationId: `original-${id}`,
    dispatchRequest: { operation: 'authorize_dispatch', input: { launch_id: `launch-${id}` } }, formalGrant: null,
    observationIncarnations: [incarnation], openingPortions: [{ handle: `opening-${id}`, text: 'Exact scientific inheritance.' }],
    disposition: 'continue', failure: null, lastNativeState: null,
    createdAt: '2026-11-02T23:23:50.056Z', updatedAt: '2026-11-03T00:19:03.316Z' }
}

/** These are deliberately the incident's historical shapes, not a fabricated
 * parked/ready snapshot. Cold recovery must preserve both outstanding meanings. */
function historicalSnapshot(execution: ParticipantExecutionRecord, uncertainInputs: string[], observedAt: string): JsonObject {
  const output = execution.executionId === outputId
  const turnId = output ? outputTurn : 'feedface-9b19-7281-85e0-6f3d080a2e44'
  const commands = [{ turnId, itemId: `command-${execution.executionId}`, processId: '66450', status: 'completed',
    exitCode: 0, descendantStatus: 'settled' }]
  return { state: output ? 'parked' : 'retained_execution', pause_operation_id: pauseId,
    participant: { executionId: execution.executionId, threadId: execution.nativeThreadId, mode: 'goal',
      lifecycle: output ? 'suspended' : 'parking', freshness: 'fresh', observedAt, goalStatus: 'paused',
      activeTurnId: turnId, latestTurn: { id: turnId, status: 'inProgress' },
      threadStatus: { type: 'active', activeFlags: [] }, pendingOwnerOperations: 0, readErrors: [],
      uncertainInputs, commandCoverage: 'connection_lifetime', commands,
      control: { executionId: execution.executionId, custodyId: execution.nativeCustodyId, held: true,
        activeInference: 0, waitingInference: 1, admittedTools: 0, blockedTools: 1, activeOwnerOperations: 0,
        unresolvedCodeModeExecutions: [], admittedToolCalls: [], commandSequence: commands.length } },
    calculations: { status: 'ready', command_coverage: 'connection_lifetime', observed_at: observedAt,
      calculations: [], unregistered_pending_commands: [] },
    nativeOutputs: { execution_id: execution.executionId, receipts: [], status: output ? 'pending' : 'ready',
      pending: output ? [{ reason: 'original_collection_outcome_unknown' }] : [] } }
}

async function seal(directory: string, name: string, value: unknown) {
  const filename = path.join(directory, name)
  const raw = Buffer.from(JSON.stringify(value) + '\n')
  await fs.promises.writeFile(filename, raw, { mode: 0o600 })
  await fs.promises.chmod(filename, 0o600)
  return { path: filename, sha256: hash(raw) }
}

async function holder(t: test.TestContext, canonicalPath: string, additionalPaths: string[] = []) {
  // A real process holds the exact file while its start identity is observed.
  // Closing its input lets its own normal exit close the file; no forced kill.
  const child: ChildProcessWithoutNullStreams = spawn(process.execPath, ['-e',
    "const f=require('node:fs');const fds=process.argv.slice(1).map(p=>f.openSync(p,'r'));process.stdout.write(fds.join(',')+'\\n');process.stdin.resume();process.stdin.once('end',()=>{for(const fd of fds)f.closeSync(fd);process.exit(0)});", canonicalPath, ...additionalPaths],
  { stdio: ['pipe', 'pipe', 'pipe'] })
  const exited = once(child, 'exit')
  const stdout = once(child.stdout, 'data')
  await Promise.race([stdout, once(child, 'error').then(([error]) => Promise.reject(error))])
  assert.ok(child.pid)
  const raw = await fs.promises.readFile(`/proc/${child.pid}/stat`, 'utf8')
  const fields = raw.slice(raw.lastIndexOf(')') + 2).trim().split(/\s+/)
  const startTicks = Number(fields[19])
  const fds = await Promise.all([canonicalPath, ...additionalPaths].map(async source => {
    const stat = await fs.promises.stat(source, { bigint: true })
    return { path: source, device: Number(stat.dev), inode: Number(stat.ino),
      bytes: Number(stat.size), uid: Number(stat.uid), mtime_ns: stat.mtimeNs.toString() }
  }))
  const identity = { pid: child.pid!, start_ticks: startTicks, canonical_fds: fds }
  let closed = false
  const close = async () => {
    if (closed) return
    child.stdin.end()
    const [code, signal] = await exited
    assert.equal(code, 0); assert.equal(signal, null)
    closed = true
  }
  t.after(close)
  return { child, identity, close }
}

async function fixture(t: test.TestContext, keepProcesses = false, settledInput = false, instructionRebind = false,
  role1Anchor = false, roster: 'all' | 'materialized' = 'all') {
  const root = await fs.promises.mkdtemp(path.join(os.tmpdir(), 'rh-stopped-recovery-'))
  t.after(async () => { await fs.promises.rm(root, { recursive: true, force: true }) })
  const runtime = path.join(root, 'runtime'), evidenceDirectory = path.join(root, 'evidence')
  await fs.promises.mkdir(runtime, { mode: 0o700 }); await fs.promises.mkdir(evidenceDirectory, { mode: 0o700 })
  const mission = 'mission-rh', workspace = path.join(root, 'workspace')
  const controlBinding = { mission_id: mission, release_sha: release, workspace_root: workspace }
  const control = new ParticipantControl({ directory: path.join(runtime, 'participant-control'), binding: controlBinding,
    accountBinding: 'same-current-account', owners: {
      async stop() { return { state: 'pending', result: { participant_quiescence: null, reason: 'original_input_and_collection_uncertain' } } },
      async prepareResume() { throw new Error('cold recovery may not resume') },
      async prepareRecoverySource() { throw new Error('cold recovery may not prepare a backup') },
      async reconcileOperation() { throw new Error('cold recovery must preserve the original pending pause') },
      async readCapacity() { throw new Error('cold recovery may not query the account') },
      async readAllowance() { throw new Error('cold recovery may not query live allowance') },
    } })
  await control.execute({ operation: 'pause', operation_id: pauseId, binding: controlBinding,
    input: { reason: 'operator', detail: 'Preserve exact work while the stopped owners reconcile.' } })
  const pause = await readStoppedParticipantControl(path.join(runtime, 'participant-control'), controlBinding, pauseId)
  const inputExecution = execution(root, inputId, inputThread, 'feedface-9551-4aed-b1e3-4dafa33b6686')
  if (role1Anchor) {
    inputExecution.role = 'role1'
    inputExecution.assignmentId = null
  }
  const outputExecution = execution(root, outputId, outputThread, 'feedface-1428-4019-ab4b-825cbd7ea4ae')
  const unstarted = execution(root, unstartedId, null, null)
  const previousRoot = path.join(root, 'previous-release'), selectedRoot = path.join(root, 'selected-release')
  if (instructionRebind) {
    for (const repoRoot of [previousRoot, selectedRoot]) {
      const owner = path.join(repoRoot, 'docs', 'systems', 'mathematical_research', 'Instructions')
      await fs.promises.mkdir(owner, { recursive: true })
      for (const name of ['AGENTS.md', 'Researcher.md']) {
        await fs.promises.writeFile(path.join(owner, name), 'Canonical fixture source: ' + name)
      }
    }
    for (const participant of [inputExecution, outputExecution, unstarted]) {
      const instructions = resolveParticipantInstructions(previousRoot, participant.role)
      participant.request = { ...participant.request, instructionHierarchy: instructions.instructionHierarchy,
        developerInstructions: [...instructions.roleInstructions, participant.request.developerInstructions].join('\n') }
    }
  }
  const attempts: Array<{ messageId: string; deliveryId: string; attemptIndex: number;
    attempt: ParticipantCommunication['deliveries'][number] }> = []
  let presentations = 0
  const communicationOwners: ParticipantCommunicationOwners = {
    async authorize() {},
    async resolve() { return { ...binding(inputExecution), acceptsInput: true } },
    async present() { presentations++; return { state: 'uncertain', reason: 'presentation_reply_unavailable' } },
    async reconcile() { throw new Error('cold reconciliation may not call native history') },
  }
  const communications = new ParticipantCommunications(path.join(runtime, 'participant-communications'), communicationOwners)
  // A settled participant still belongs to an existing communication store;
  // an empty store is distinct from losing that owner's directory.
  if (settledInput) await fs.promises.mkdir(path.join(runtime, 'participant-communications'), { mode: 0o700 })
  for (let i = 0; i < (settledInput ? 0 : 2); i++) {
    const result = await communications.execute({ operation: 'send', operation_id: `original-message-${i}`,
      target: { kind: 'participant', id: inputExecution.participantId }, attention: 'next_input',
      body: `Original pending scientific notice ${i}; it has not been accepted or examined.` },
    { participantId: 'author', executionId: 'author-execution', nativeThreadId: 'author-thread' })
    const message = result.communication as ParticipantCommunication
    const attempt = message.deliveries[0]!
    attempts.push({ messageId: message.message_id, deliveryId: attempt.delivery_id, attemptIndex: 0, attempt })
    // Ordering, not elapsed-time inference, joins each one-attempt presentation
    // to its exact request; the next fixture attempt has a distinct timestamp.
    await new Promise(resolve => setTimeout(resolve, 5))
  }
  const head: ParticipantCodeModeCollection = { custodyId: outputExecution.nativeCustodyId!, turnId: outputTurn,
    callId: outputCall, cellId: '18', ordinal: 0, pendingOperationId: null, lastRetainedOperationId: null, collected: false }
  const collectionKey = hash(JSON.stringify([head.custodyId, head.turnId, head.callId, head.cellId]))
  const pollId = hash(`${outputId}\0host-code-mode:${collectionKey}:0`)
  head.pendingOperationId = pollId
  outputExecution.nativeCodeModeCollections[collectionKey] = head
  const observedAt = new Date().toISOString()
  inputExecution.lastNativeState = historicalSnapshot(inputExecution, attempts.map(item => item.deliveryId), observedAt)
  if (settledInput) {
    inputExecution.phase = 'suspended'
    inputExecution.lastNativeState.state = 'parked'
    asObject(inputExecution.lastNativeState.participant).lifecycle = 'suspended'
  }
  outputExecution.lastNativeState = historicalSnapshot(outputExecution, [], observedAt)
  const store = new ParticipantStateStore(path.join(runtime, 'participants.json'), mission)
  await store.load()
  const executions = roster === 'all' ? [inputExecution, outputExecution, unstarted] : [inputExecution, outputExecution]
  await store.update(state => { state.executions = Object.fromEntries(executions.map(e => [e.executionId, e])) })
  const results = new ParticipantResultCustody(path.join(runtime, 'participant-results'))
  const operations = new ParticipantOperationCustody(path.join(runtime, 'participant-operations'), results)
  const originalPoll = { tool: 'host_code_mode_collection', source: { kind: 'host_native_execution_observation',
    execution_id: outputId, native_thread_id: outputThread, custody_id: head.custodyId },
  operation: { operationId: pollId, action: 'poll', custodyId: head.custodyId,
    turnId: outputTurn, callId: outputCall, cellId: '18' } }
  await operations.begin(pollId, binding(outputExecution), originalPoll)
  const events: JsonObject[] = []
  async function rejection(execution: ParticipantExecutionRecord, sequence: number, method: string, errorText: string, timestamp: string) {
    const identity = { mission_id: mission, epoch_id: execution.executionId, thread_id: execution.nativeThreadId,
      turn_id: execution.executionId === outputId ? outputTurn : 'feedface-9b19-7281-85e0-6f3d080a2e44' }
    const handle = { complete: true, start_byte: 0, end_byte: Buffer.byteLength(errorText), total_bytes: Buffer.byteLength(errorText),
      sha256: hash(errorText), revision: sequence + 1, incarnation }
    events.push({ sequence, identity, source_method: method, incarnation, received_at: timestamp,
      phase: 'received', details: { stage: 'request_dispatch' } },
    { sequence: sequence + 1, identity, source_method: method, incarnation, received_at: timestamp,
      phase: 'rejected', details: { actual: -32600 }, caused_by: { sequence, incarnation }, content: [handle] })
    const error = await seal(evidenceDirectory, `negative-${sequence}.json`, { data: { availability: 'available', kind: 'content',
      text: errorText, handle, source: { release_sha: release }, selection: { mission_id: mission } } })
    return { requestSequence: sequence, responseSequence: sequence + 1, error }
  }
  const inputReconciliations: StoppedParticipantRecoveryRequest['input_reconciliations'] = []
  for (const [index, item] of attempts.entries()) inputReconciliations.push({ executionId: inputId,
    messageId: item.messageId, deliveryId: item.deliveryId, attemptIndex: item.attemptIndex,
    expectedAttemptSha256: participantDigest(item.attempt), presentationSha256: hash(item.attempt.presentation!),
    rejection: await rejection(inputExecution, 43406 + index * 81, 'thread/managed/input',
      'managed input requires held, settled tool and inference admission', item.attempt.attempted_at) })
  const outputRejection = await rejection(outputExecution, 63266, 'thread/managed/codeMode',
    'original code-mode execution is not in current custody', observedAt)

  const outputValue = [{ type: 'input_text', text: 'Script failed\nWall time 0.1 seconds\nOutput:\n' },
    { type: 'input_text', text: 'Exact original model-visible mathematical output; retain the qualification.' }]
  const records = [
    { timestamp: observedAt, ordinal: 1, type: 'session_meta', payload: { id: outputThread, cli_version: '0.153.4' } },
    { timestamp: observedAt, ordinal: 2, type: 'response_item', payload: { type: 'custom_tool_call', id: 'ctc-original',
      call_id: outputCall, name: 'exec', input: 'return originalComputation()',
      internal_chat_message_metadata_passthrough: { turn_id: outputTurn } } },
    { timestamp: observedAt, ordinal: 3, type: 'response_item', payload: { type: 'custom_tool_call_output', id: outputItem,
      call_id: outputCall, name: 'exec', output: outputValue,
      internal_chat_message_metadata_passthrough: { turn_id: outputTurn } } },
  ]
  const rawRecords = records.map(record => JSON.stringify(record) + '\n')
  const canonicalPath = path.join(root, `rollout-2026-11-02T23-44-38-${outputThread}.jsonl`)
  const inputCanonicalPath = path.join(root, `rollout-2026-11-02T23-24-06-${inputThread}.jsonl`)
  await fs.promises.writeFile(canonicalPath, rawRecords.join(''), { mode: 0o600 })
  await fs.promises.writeFile(inputCanonicalPath, JSON.stringify({ ordinal: 1, type: 'session_meta', payload: { id: inputThread } }) + '\n', { mode: 0o600 })
  const inputHolder = await holder(t, inputCanonicalPath), outputHolder = await holder(t, canonicalPath)
  const beforeAt = new Date().toISOString()
  const cgroup = `/system.slice/rh-cold-fixture-${randomUUID()}.service`
  const before = { observed_at: beforeAt, unit: { ActiveState: 'deactivating', MainPID: String(inputHolder.child.pid),
    InvocationID: randomUUID().replaceAll('-', ''), ControlGroup: cgroup },
  processes: [inputHolder.identity, outputHolder.identity] }
  if (!keepProcesses) { await inputHolder.close(); await outputHolder.close() }
  const after = { observed_at: new Date().toISOString(), unit: { ActiveState: 'inactive', MainPID: '0',
    InvocationID: before.unit.InvocationID, ControlGroup: cgroup }, processes: [] }
  const stat = await fs.promises.stat(canonicalPath, { bigint: true })
  let offset = Buffer.byteLength(rawRecords[0]!)
  const selectedRecords = rawRecords.slice(1).map((rawLine, index) => {
    const record = { kind: index === 0 ? 'execute_call' : 'execute_output', byte_offset: offset,
      end_byte_offset: offset + Buffer.byteLength(rawLine), ordinal: index + 2,
      sha256: hash(rawLine), raw_line: rawLine }
    offset = record.end_byte_offset
    return record
  })
  const terminal = { schema_version: 'workstation_control.rh_native_terminal_evidence.v1', status: 'terminal_preserved',
    selection: { thread_id: outputThread, original_turn_id: outputTurn, original_call_id: outputCall, cell_id: '18',
      expected_terminal_item_id: outputItem },
    source: { path: canonicalPath, device: Number(stat.dev), inode: Number(stat.ino), uid: Number(stat.uid),
      extent_bytes: Number(stat.size), mtime_ns: stat.mtimeNs.toString(), sha256: hash(rawRecords.join('')),
      rollout_id: outputThread, first_ordinal: 1, last_ordinal: 3 },
    validation: { session_meta_thread_match: true, canonical_order_verified: true, complete_extent: true, records_scanned: 3 },
    not_established_reason: null,
    terminal: { origin: 'original_execute', turn_id: outputTurn, call_id: outputCall, item_id: outputItem,
      outcome: 'failed', native_source: 'original_execute', status_provenance: 'native_execute_response', record_index: 1,
      identity_basis: 'original_execute_call', runtime_cell_id: null as string | null, prompt_originating_call_id: null as string | null },
    terminal_output: { scope: 'canonical_model_visible_result', raw_json: JSON.stringify(outputValue),
      bytes: Buffer.byteLength(JSON.stringify(outputValue)), sha256: hash(JSON.stringify(outputValue)) }, records: selectedRecords }
  const status = { result: { binding: controlBinding, state: pause.state,
    host: { participants: { restriction_active: true, stopping: true, unresolved_material_custody: [],
      executions: executions.map(value => ({ ...value,
        requestBindingMetadata: participantRequestBindingMetadata(value.request) })) } } } }
  const request: StoppedParticipantRecoveryRequest = {
    schema_version: 'workstation_control.rh_stopped_participant_recovery_request.v1', operation_id: `cold-${randomUUID()}`,
    mission_id: mission, release_sha: release, workspace_root: workspace, runtime_dir: runtime,
    participant_index_sha256: (await store.readStoppedRecoveryState()).participantIndexSha256,
    anchor_execution_id: inputId, original_pause: { operation_id: pauseId, revision: pause.state.revision,
      state_sha256: pause.stateSha256, operation_sha256: pause.operationSha256 },
    evidence: { status: await seal(evidenceDirectory, 'status.json', status),
      processes_before: await seal(evidenceDirectory, 'before.json', before),
      processes_after: await seal(evidenceDirectory, 'after.json', after),
      observations: await seal(evidenceDirectory, 'observations.json', { source_binding: release, observations: events }) },
    input_reconciliations: inputReconciliations,
    collection_reconciliations: [{ executionId: outputId, collectionKey, expectedHead: head,
      rejection: outputRejection, terminal: await seal(evidenceDirectory, 'terminal.json', terminal) }],
  }
  const baseline = await store.readStoppedRecoveryState()
  const readState = () => new ParticipantStateStore(path.join(runtime, 'participants.json'), mission).readStoppedRecoveryState()
  const storedAttempt = (index: number) => communications.readStoppedPreparation(attempts[index]!.messageId, attempts[index]!.deliveryId, 0)
  t.after(async () => { await control.close() })
  return { root, runtime, evidenceDirectory, request, baseline, store, readState, communications, results, operations, control,
    attempts, storedAttempt, presentations: () => presentations, inputExecution, outputExecution, unstarted,
    collectionKey, originalPoll, pollId, status, before, after, events, terminal, canonicalPath,
    inputHolder, outputHolder, previousRoot, selectedRoot }
}

test('a maintenance request binds each refusal and failed registration once, before any recovery operation',rootLane,async t=>{
  const f=await fixture(t), {evidence,...base}=f.request
  const refusal=(thread:string)=>({execution_id:base.anchor_execution_id,native_thread_id:thread,custody_id:'helper-'+thread,
    turn_id:'turn-'+thread,item_id:'item-'+thread,canonical_item:{path:f.canonicalPath,start_byte:0,end_byte:1,sha256:hash(thread)}})
  const failed=Array.from({length:5},(_,i)=>({execution_id:outputId,calculation_id:'registration-'+i}))
  const refs={cells:[],status:evidence!.status,processes_before:evidence!.processes_before,processes_after:evidence!.processes_after,
    service_scope:evidence!.processes_after,startup_refusals:[refusal('one'),refusal('two')],failed_calculations:failed}
  const request={...base,input_reconciliations:[],collection_reconciliations:[],contained_pending_outputs:refs}
  const read=(change:JsonObject)=>readStoppedParticipantRecovery({...request,contained_pending_outputs:{...refs,...change}})
  assert.equal((await read({})).status,'not_started')
  await assert.rejects(read({failed_calculations:[...failed,failed[0]]}),/maintenance_inventory_invalid/)
  await assert.rejects(read({unavailable_calculations:[failed[0]]}),/maintenance_inventory_invalid/)
  await assert.rejects(read({startup_refusals:[refusal('one'),refusal('one')]}),/maintenance_inventory_invalid/)
  await assert.rejects(read({startup_refusals:[{...refusal('one'),process_id:'not-a-prelaunch-refusal'}]}),/refusal_selector_invalid/)
  const {startup_refusals,...unanchored}=refs
  await assert.rejects(readStoppedParticipantRecovery({...request,contained_pending_outputs:unanchored}),/inventory_invalid/)
  assert.equal((await f.readState()).participantIndexSha256,f.baseline.participantIndexSha256)
})

test('held maintenance CLI reports both original family failures without issuing verification', {
  skip: rootLane.skip || (os.hostname() !== 'staging.example.invalid' && 'requires the isolated RH staging mount namespace'),
}, async t => {
  const f = await fixture(t, true, true, false, true, 'materialized')
  const { workspace_root, mission_id, release_sha, runtime_dir } = f.request
  const binding = { workspace_root, mission_id, release_sha, runtime_dir }
  const workers = [f.inputExecution, f.outputExecution]
  const original = await f.store.readHeldRecoveryState()
  const machine = path.join(f.root, 'machine'), group = path.join(f.root, 'service-processes')
  await fs.promises.mkdir(path.join(machine, 'account-selector'), { recursive: true })
  await fs.promises.mkdir(group)
  await fs.promises.mkdir(workspace_root, { recursive: true })
  const scientificStore = path.join(workspace_root, 'workspace.sqlite3')
  execFileSync('python3', ['-c', 'import sqlite3, sys; db=sqlite3.connect(sys.argv[1]); db.execute("PRAGMA user_version = 1"); db.close()', scientificStore])
  const storeStat = await fs.promises.stat(scientificStore)
  const selection = { registration_id: 'registration-one', selection_revision: 7, native_account_id: 'fixture-account' }
  await seal(machine, 'active-mission.json', binding)
  await seal(path.join(machine, 'account-selector'), 'selection.json', { pending: null, selected_account_id: selection.registration_id,
    revision: selection.selection_revision, observation: { account_id: selection.native_account_id } })
  const service = '/system.slice/vector-mosaic-rh-mission.service'
  await fs.promises.writeFile(path.join(group, 'cgroup.procs'), f.before.processes.map(p => p.pid).join('\n') + '\n')
  const before = { ...f.before, unit: { ...f.before.unit, ActiveState: 'active', ControlGroup: service } }
  const scope = { cgroup_path: service, boot_id: (await fs.promises.readFile('/proc/sys/kernel/random/boot_id', 'utf8')).trim(),
    machine_id: (await fs.promises.readFile('/etc/machine-id', 'utf8')).trim() }
  const rows = workers.map(e => ({ ...e, lastNativeState: { ...e.lastNativeState! },
    requestBindingMetadata: participantRequestBindingMetadata(e.request), native_helpers: [], pending_native_output_collections: [] }))
  rows[0]!.lastNativeState.pause_operation_id = 'missing-original-pause'
  rows[1]!.nativeCustodyId = 'different-native-session'
  const participants = { ...f.status.result.host.participants, executions: rows, mission_id, pending_direction_operations: [] }
  const status = { result: { ...f.status.result, host: { initialized: true, closed: false, recovery: { status: 'ready' }, participants } } }
  const sealed = (name: string, value: unknown) => seal(f.evidenceDirectory, name, value)
  const capture = await sealed('held-cut.json', { schema: 'rh.maintenance_held_before_cut.v1', binding, original_pause: pauseId,
    invocation: before.unit.InvocationID, source_selection: selection, role1_goal: 'goal-one',
    scientific: { store_device: storeStat.dev, store_inode: storeStat.ino, role1_holder: f.inputExecution.participantId,
      holder_generation: 1, role1_thread: inputThread, role1_goal: 'goal-one' },
    cohort: { workers: workers.map(({ executionId, nativeThreadId, launchId, participantId, responsibilityId, assignmentId, role }) =>
      ({ identity: { executionId, nativeThreadId, launchId, participantId, responsibilityId, assignmentId, role } })) },
    evidence: { status: await sealed('held-status.json', status), processes_before: await sealed('held-processes.json', before),
      scope_before: await sealed('held-origin.json', scope), obligations: await sealed('held-obligations.json', { startup_refusals: [], failed_calculations: [] }) } })

  // The CLI reads its fixed host and cgroup paths in a private, read-only projection.
  // /proc remains live so it must authenticate both original rollout holders by PID and start time.
  const cli = fileURLToPath(new URL('./participant-maintenance-preflight.js', import.meta.url))
  const run = spawnSync('bwrap', ['--die-with-parent', '--ro-bind', '/', '/', '--tmpfs', '/etc',
    '--ro-bind', '/etc/machine-id', '/etc/machine-id', '--ro-bind', machine, '/etc/vector-mosaic/rh-mission',
    '--tmpfs', '/sys/fs/cgroup', '--ro-bind', group, '/sys/fs/cgroup' + service,
    '--', process.execPath, cli, capture.path, capture.sha256], { encoding: 'utf8' })
  assert.ifError(run.error)
  assert.equal(run.status, 2, run.stderr || run.stdout)
  const failures = [{ execution_id: inputId, reason: 'stopped_recovery_original_family_pause_unestablished' },
    { execution_id: outputId, reason: 'stopped_recovery_peer_execution_binding_changed' }]
  const report = JSON.parse(run.stdout.trim())
  assert.deepEqual(report, { status: 'blocked', reason: 'maintenance_preflight_family_' + inputId + '_' + failures[0]!.reason,
    family_failures: failures })
  assert.equal((await f.store.readHeldRecoveryState()).participantIndexSha256, original.participantIndexSha256)
})

test('completed stopped recovery survives canonical operation rereads without changing original request or receipt bytes', rootLane, async t => {
  const f = await fixture(t, false, false, true)
  const complete = ParticipantOperationCustody.prototype.complete
  let interrupted = false
  const injected = t.mock.method(ParticipantOperationCustody.prototype, 'complete', async function (
    this: ParticipantOperationCustody, ...args: Parameters<ParticipantOperationCustody['complete']>
  ) {
    await complete.apply(this, args)
    if (args[0] === f.request.operation_id && !interrupted) {
      interrupted = true
      throw new Error('fixture caller lost the reply after durable master completion')
    }
  })
  await assert.rejects(applyStoppedParticipantRecovery(f.request), /fixture caller lost the reply/)
  injected.mock.restore()

  // Reopen all owners from actual split-store and canonical operation files.
  const freshStore = new ParticipantStateStore(path.join(f.runtime, 'participants.json'), f.request.mission_id)
  const current = await freshStore.load()
  const freshResults = new ParticipantResultCustody(path.join(f.runtime, 'participant-results'))
  const freshOperations = new ParticipantOperationCustody(path.join(f.runtime, 'participant-operations'), freshResults)
  const master = await freshOperations.read(f.request.operation_id, binding(f.inputExecution))
  assert.equal(master.state, 'completed')
  for (const original of [f.inputExecution, f.outputExecution]) {
    const child = await freshOperations.read(`${f.request.operation_id}:execution:${original.executionId}`, binding(original))
    assert.equal(child.state, 'completed')
    const baseline = (child.request as { baseline: ParticipantExecutionRecord }).baseline
    const retained = current.executions[original.executionId]!
    assert.equal(participantDigest(baseline.request), participantDigest(retained.request))
    const canonicalMetadata = participantRequestBindingMetadata(baseline.request)
    const retainedMetadata = participantRequestBindingMetadata(retained.request)
    assert.notEqual(canonicalMetadata.dynamicToolsSha256, retainedMetadata.dynamicToolsSha256)
    assert.notEqual(canonicalMetadata.selectedCapabilitiesSha256, retainedMetadata.selectedCapabilitiesSha256)
    assert.deepEqual(retainedMetadata, participantRequestBindingMetadata(original.request))
    assert.deepEqual(retained.lastNativeState, original.lastNativeState)
    await validateParticipantRecoveryReferences(retained, freshOperations, freshResults)
  }
  const retainedBytes = async () => {
    const files: Record<string, string> = {}
    const visit = async (directory: string): Promise<void> => {
      for (const entry of await fs.promises.readdir(directory, { withFileTypes: true })) {
        const filename = path.join(directory, entry.name)
        if (entry.isDirectory()) await visit(filename)
        else files[path.relative(f.root, filename)] = hash(await fs.promises.readFile(filename))
      }
    }
    await visit(f.runtime); await visit(f.evidenceDirectory)
    return files
  }
  const beforeRead = await retainedBytes()
  const read = await readStoppedParticipantRecovery(f.request)
  assert.equal(read.status, 'completed')
  assert.deepEqual(await applyStoppedParticipantRecovery(f.request), read)
  assert.deepEqual(await retainedBytes(), beforeRead, 'completed read/apply must preserve original receipts, evidence and split-store bytes')

  const retained = current.executions[outputId]!
  const rebound = structuredClone(retained)
  rebound.request = rebindParticipantInstructions(retained.request, retained.role, f.selectedRoot)
  assert.notEqual(rebound.request.developerInstructions, retained.request.developerInstructions)
  assert.equal(rebound.request.instructionHierarchy?.authorityRoot,
    resolveParticipantInstructions(f.selectedRoot, retained.role).instructionHierarchy.authorityRoot)
  await validateParticipantRecoveryReferences(rebound, freshOperations, freshResults, f.selectedRoot)

  const laterRoot = path.join(path.dirname(f.selectedRoot), 'later-current-release')
  await fs.promises.cp(f.selectedRoot, laterRoot, { recursive: true })
  await fs.promises.appendFile(path.join(laterRoot, 'docs/systems/mathematical_research/Instructions/AGENTS.md'),
    '\nCurrent policy permits one organic generation.\n')
  await validateParticipantRecoveryReferences(rebound, freshOperations, freshResults, laterRoot)

  const changedTool = structuredClone(rebound)
  const tool = changedTool.request.dynamicTools![0]!
  asObject(asObject(asObject(tool.inputSchema).properties).zeta).type = 'integer'
  await assert.rejects(validateParticipantRecoveryReferences(changedTool, freshOperations, freshResults, f.selectedRoot),
    /stopped_recovery_original_request_changed/)
  const changedCapability = structuredClone(rebound)
  const capabilities = changedCapability.request.selectedCapabilities!
  changedCapability.request.selectedCapabilities = { ...capabilities,
    mcpServers: [{ ...capabilities.mcpServers[0]!, enabledTools: ['different_tool'] }] }
  await assert.rejects(validateParticipantRecoveryReferences(changedCapability, freshOperations, freshResults, f.selectedRoot),
    /stopped_recovery_original_request_changed/)
  assert.deepEqual(await retainedBytes(), beforeRead)
  assert.equal((await freshOperations.read(f.pollId, binding(f.outputExecution))).state, 'pending')
  assert.equal(f.presentations(), 2, 'completed recovery never resends original notices')
})

test('stopped reconciliation preserves exact uncertain input, pending poll, historical snapshots and original pause', rootLane, async t => {
  const f = await fixture(t)
  const indexBefore = await fs.promises.readFile(path.join(f.runtime, 'participants.json'))
  const operationDirectory = path.join(f.runtime, 'participant-operations')
  const inspection = await inspectStoppedParticipantRecovery(f.request)
  assert.equal(inspection.status, 'ready')
  assert.deepEqual(await fs.promises.readFile(path.join(f.runtime, 'participants.json')), indexBefore)
  assert.equal((await readStoppedParticipantRecovery(f.request)).status, 'not_started')
  assert.equal((await f.operations.read(f.pollId, binding(f.outputExecution))).state, 'pending')
  assert.ok((await fs.promises.readdir(operationDirectory)).length > 0)
  const applied = await applyStoppedParticipantRecovery(f.request)
  assert.equal(applied.status, 'completed'); assert.equal(applied.participant_quiescence, null)
  const current = (await f.readState()).state
  for (const original of [f.inputExecution, f.outputExecution]) {
    const execution = current.executions[original.executionId]!
    assert.deepEqual(execution.request, original.request)
    assert.deepEqual(execution.lastNativeState, original.lastNativeState)
    assert.equal(execution.phase, original.phase)
    assert.equal(execution.disposition, original.disposition)
    assert.equal(execution.pendingStoppedRecovery, undefined)
    assert.equal(execution.closedNativeCustodyRecovery?.[original.nativeCustodyId!]?.kind, 'external_containment_reconciled')
    await validateParticipantRecoveryReferences(execution, f.operations, f.results)
  }
  assert.deepEqual(current.executions[unstartedId], f.baseline.state.executions[unstartedId])
  for (let i = 0; i < 2; i++) {
    const attempt = await f.storedAttempt(i)
    assert.deepEqual(attempt.outcome, f.attempts[i]!.attempt.outcome)
    assert.equal(attempt.native_prepared, undefined)
    assert.equal(attempt.reconciliation?.reason, 'native_prepare_not_admitted')
    assert.equal(participantEffectiveInputOutcome(attempt).state, 'unavailable')
  }
  const head = current.executions[outputId]!.nativeCodeModeCollections[f.collectionKey]!
  assert.equal(head.collected, false); assert.equal(head.pendingOperationId, f.pollId)
  assert.equal(head.lastRetainedOperationId, null); assert.equal(isCollectionSettled(head), true)
  assert.deepEqual((await f.operations.read(f.pollId, binding(f.outputExecution))).request, f.originalPoll)
  assert.equal((await f.operations.read(f.pollId, binding(f.outputExecution))).state, 'pending')
  const pause = await readStoppedParticipantControl(path.join(f.runtime, 'participant-control'),
    { mission_id: f.request.mission_id, release_sha: release, workspace_root: f.request.workspace_root }, pauseId)
  assert.equal(pause.operation.state, 'pending'); assert.equal(pause.stateSha256, f.request.original_pause.state_sha256)
  assert.equal(pause.operationSha256, f.request.original_pause.operation_sha256)
  await assert.rejects(f.control.admit(async () => 'must not resume'), /participant_execution_paused/)
  assert.equal(f.presentations(), 2, 'cold operation never resends the original notices')
  const beforeReplay = await fs.promises.readFile(path.join(f.runtime, 'participants.json'))
  assert.deepEqual(await applyStoppedParticipantRecovery(f.request), applied)
  assert.deepEqual(await fs.promises.readFile(path.join(f.runtime, 'participants.json')), beforeReplay)
})

test('stopped reconciliation preserves an interrupted repeat pause with unchanged held custody', rootLane, async t => {
  const f = await fixture(t, false, true)
  const original = structuredClone(f.inputExecution.lastNativeState!)
  const retained = structuredClone(original)
  // A final successful pre-exit census advances these timestamps. The next
  // original pause writes only suspending before its hold encounters the closed
  // native process. Do not turn this historical fresh envelope into a new read.
  asObject(retained.participant).observedAt = f.before.observed_at
  asObject(retained.calculations).observed_at = f.before.observed_at
  await f.store.update(state => {
    const execution = state.executions[inputId]!
    execution.phase = 'suspending'
    execution.lastNativeState = retained
    execution.updatedAt = f.after.observed_at
  })
  f.request.participant_index_sha256 = (await f.readState()).participantIndexSha256
  assert.equal((await inspectStoppedParticipantRecovery(f.request)).status, 'ready')
  // The phase exception must not hide changed active work or admit a resumed
  // execution. Each rejection occurs before any recovery operation is created.
  await f.store.update(state => {
    asObject(asObject(state.executions[inputId]!.lastNativeState!.participant).control).activeInference = 1
  })
  f.request.participant_index_sha256 = (await f.readState()).participantIndexSha256
  await assert.rejects(inspectStoppedParticipantRecovery(f.request), /participant_binding_changed/)
  assert.equal((await readStoppedParticipantRecovery(f.request)).status, 'not_started')
  await f.store.update(state => {
    state.executions[inputId]!.lastNativeState = structuredClone(retained)
    state.executions[inputId]!.phase = 'running'
  })
  f.request.participant_index_sha256 = (await f.readState()).participantIndexSha256
  await assert.rejects(inspectStoppedParticipantRecovery(f.request), /participant_binding_changed/)
  await f.store.update(state => { state.executions[inputId]!.phase = 'suspending' })
  f.request.participant_index_sha256 = (await f.readState()).participantIndexSha256
  const applied = await applyStoppedParticipantRecovery(f.request)
  assert.equal(applied.status, 'completed'); assert.equal(applied.participant_quiescence, null)
  const current = (await f.readState()).state.executions[inputId]!
  assert.equal(current.phase, 'suspending')
  assert.deepEqual(current.lastNativeState, retained)
  assert.deepEqual(f.status.result.host.participants.executions[0]!.lastNativeState, original)
  assert.equal(f.status.result.host.participants.executions[0]!.phase, 'suspended')
  await validateParticipantRecoveryReferences(current, f.operations, f.results)
  assert.equal((await f.operations.read(f.pollId, binding(f.outputExecution))).state, 'pending')
  const pause = await readStoppedParticipantControl(path.join(f.runtime, 'participant-control'),
    { mission_id: f.request.mission_id, release_sha: release, workspace_root: f.request.workspace_root }, pauseId)
  assert.equal(pause.operation.state, 'pending')
  assert.equal(pause.stateSha256, f.request.original_pause.state_sha256)
  assert.equal(pause.operationSha256, f.request.original_pause.operation_sha256)
  assert.equal(f.presentations(), 0)
})

test('stopped reconciliation rejects still-live original processes before creating a recovery operation', rootLane, async t => {
  const f = await fixture(t, true)
  await assert.rejects(applyStoppedParticipantRecovery(f.request), /original_process_still_present/)
  assert.equal((await readStoppedParticipantRecovery(f.request)).status, 'not_started')
  assert.deepEqual((await f.readState()).state, f.baseline.state)
  await f.inputHolder.close(); await f.outputHolder.close()
})

test('stopped reconciliation rejects forged RPC attribution and a changed held scientific snapshot', rootLane, async t => {
  const f = await fixture(t)
  const response = f.events.find(event => event.sequence === f.request.input_reconciliations[0]!.rejection.responseSequence)!
  asObject(response.caused_by).sequence = 999
  f.request.evidence.observations = await seal(f.evidenceDirectory, 'observations.json', { source_binding: release, observations: f.events })
  await assert.rejects(applyStoppedParticipantRecovery(f.request), /original_rpc_binding_changed/)
  asObject(response.caused_by).sequence = f.request.input_reconciliations[0]!.rejection.requestSequence
  f.request.evidence.observations = await seal(f.evidenceDirectory, 'observations.json', { source_binding: release, observations: f.events })
  const statusRow = f.status.result.host.participants.executions[0]!
  statusRow.lastNativeState = { ...statusRow.lastNativeState, state: 'parked' }
  f.request.evidence.status = await seal(f.evidenceDirectory, 'status.json', f.status)
  await assert.rejects(applyStoppedParticipantRecovery(f.request), /snapshot|binding|original_execution/)
  assert.equal((await readStoppedParticipantRecovery(f.request)).status, 'not_started')
  assert.deepEqual((await f.readState()).state, f.baseline.state)
})

test('stopped reconciliation rejects a forged canonical body and changed actual canonical source bytes', rootLane, async t => {
  const f = await fixture(t)
  // The actual canonical direct-exec envelope has no runtime cell stamp. The
  // selector is not evidence: even an equal caller-supplied cell cannot turn
  // the narrower original-call proof into independent canonical cell identity.
  f.terminal.terminal.runtime_cell_id = '18'
  f.request.collection_reconciliations[0]!.terminal = await seal(f.evidenceDirectory, 'terminal.json', f.terminal)
  await assert.rejects(applyStoppedParticipantRecovery(f.request), /terminal_origin_invalid/)
  f.terminal.terminal.runtime_cell_id = null
  f.terminal.terminal.prompt_originating_call_id = '18'
  f.request.collection_reconciliations[0]!.terminal = await seal(f.evidenceDirectory, 'terminal.json', f.terminal)
  await assert.rejects(applyStoppedParticipantRecovery(f.request), /terminal_record_join_invalid/)
  f.terminal.terminal.prompt_originating_call_id = null
  const output = f.terminal.terminal_output
  output.raw_json = JSON.stringify([{ type: 'input_text', text: 'A replacement is not the original result.' }])
  output.bytes = Buffer.byteLength(output.raw_json); output.sha256 = hash(output.raw_json)
  f.request.collection_reconciliations[0]!.terminal = await seal(f.evidenceDirectory, 'terminal.json', f.terminal)
  await assert.rejects(applyStoppedParticipantRecovery(f.request), /terminal.*join|terminal.*record|terminal.*binding|canonical.*output/)
  assert.deepEqual((await f.readState()).state, f.baseline.state)
  const originalBody = JSON.stringify(asObject(JSON.parse(f.terminal.records[1]!.raw_line).payload).output)
  output.raw_json = originalBody; output.bytes = Buffer.byteLength(originalBody); output.sha256 = hash(originalBody)
  f.request.collection_reconciliations[0]!.terminal = await seal(f.evidenceDirectory, 'terminal.json', f.terminal)
  await fs.promises.appendFile(f.canonicalPath, '{}\n')
  await assert.rejects(applyStoppedParticipantRecovery(f.request), /canonical.*changed|canonical.*identity|canonical.*source|terminal_source_changed/)
  assert.equal((await readStoppedParticipantRecovery(f.request)).status, 'not_started')
})

test('stopped reconciliation requires an unambiguous retained native cell for a direct original-call terminal', rootLane, async t => {
  const f = await fixture(t)
  await f.store.update(state => {
    const execution = state.executions[outputId]!
    const different = { ...execution.nativeCodeModeCollections[f.collectionKey]!, cellId: '19', pendingOperationId: 'different-pending-poll' }
    const key = hash(JSON.stringify([different.custodyId, different.turnId, different.callId, different.cellId]))
    execution.nativeCodeModeCollections[key] = different
  })
  f.request.participant_index_sha256 = (await f.readState()).participantIndexSha256
  await assert.rejects(inspectStoppedParticipantRecovery(f.request), /terminal_collection_identity_ambiguous/)
  assert.equal((await readStoppedParticipantRecovery(f.request)).status, 'not_started')
  assert.equal((await f.operations.read(f.pollId, binding(f.outputExecution))).state, 'pending')
  assert.equal(f.presentations(), 2)
})

test('stopped reconciliation keeps partial cross-owner publication fenced and resumes the same original operation', rootLane, async t => {
  const f = await fixture(t)
  const reconcile = ParticipantStateStore.prototype.reconcileStoppedNativeCustody
  let interrupted = false
  const injected = t.mock.method(ParticipantStateStore.prototype, 'reconcileStoppedNativeCustody', async function (
    this: ParticipantStateStore, input: Parameters<ParticipantStateStore['reconcileStoppedNativeCustody']>[0],
  ) {
    await reconcile.call(this, input)
    if (!interrupted) { interrupted = true; throw new Error('fixture interruption after first physical closure publication') }
  })
  await assert.rejects(applyStoppedParticipantRecovery(f.request), /fixture interruption/)
  injected.mock.restore()
  const partial = (await f.readState()).state
  assert.ok(partial.executions[inputId]!.pendingStoppedRecovery)
  assert.ok(partial.executions[outputId]!.pendingStoppedRecovery)
  await assert.rejects(validateParticipantRecoveryReferences(partial.executions[inputId]!, f.operations, f.results), /application_pending/)
  assert.equal((await readStoppedParticipantRecovery(f.request)).status, 'pending')
  assert.equal((await applyStoppedParticipantRecovery(f.request)).status, 'completed')
  assert.equal(f.presentations(), 2)
  assert.equal((await f.operations.read(f.pollId, binding(f.outputExecution))).state, 'pending')
  assert.deepEqual((await f.readState()).state.executions[inputId]!.lastNativeState, f.inputExecution.lastNativeState)
})

for (const boundary of ['execution', 'recovery'] as const) {
  test(`stopped reconciliation resumes ${boundary} result publication without replacing original receipt bytes`, rootLane, async t => {
    const f = await fixture(t)
    const retain = ParticipantResultCustody.prototype.retain
    let interrupted = false, retainedDigest: string | undefined
    const schema = boundary === 'execution' ? 'workstation_control.rh_stopped_participant_execution_receipt.v1'
      : 'workstation_control.rh_stopped_participant_recovery_receipt.v1'
    const injected = t.mock.method(ParticipantResultCustody.prototype, 'retain', async function (
      this: ParticipantResultCustody, value: JsonObject, caller: ParticipantBinding, operationId: string,
    ) {
      const retained = await retain.call(this, value, caller, operationId)
      if (value.schema_version === schema && !interrupted) {
        interrupted = true; retainedDigest = retained.payloadSha256
        throw new Error(`fixture interruption after ${boundary} response bytes before completion marker`)
      }
      return retained
    })
    await assert.rejects(applyStoppedParticipantRecovery(f.request), /fixture interruption/)
    injected.mock.restore()
    assert.equal((await readStoppedParticipantRecovery(f.request)).status, 'pending')
    assert.equal((await applyStoppedParticipantRecovery(f.request)).status, 'completed')
    const ownerId = boundary === 'execution' ? `${f.request.operation_id}:execution:${inputId}` : f.request.operation_id
    const original = await f.operations.read(ownerId, binding(f.inputExecution))
    assert.equal(original.state, 'completed')
    assert.equal(hash(JSON.stringify(original.response)), retainedDigest)
    assert.equal(f.presentations(), 2)
    assert.deepEqual((await f.readState()).state.executions[outputId]!.lastNativeState, f.outputExecution.lastNativeState)
  })
}

test('stopped recovery accepts only the original completed Role1 Goal correction on the exact unchanged dispatch', rootLane, async t => {
  const f = await fixture(t, false, false, false, true)
  await applyStoppedParticipantRecovery(f.request)
  const original = (await f.readState()).state.executions[inputId]!
  const corrected = structuredClone(original)
  const objective = 'Follow the current Mission-owned mathematical objective.'
  corrected.request = { ...corrected.request, objective }
  const check = (current: ParticipantExecutionRecord) => validateParticipantRecoveryReferences(current, f.operations, f.results)
  const { id, request } = role1GoalCorrection(original, original.request.objective, objective)
  const caller = binding(original)
  await assert.rejects(check(corrected), /original_request_changed/)
  await f.operations.begin(id, caller, request)
  await assert.rejects(check(corrected), /original_request_changed/)
  await f.operations.complete(id, caller, request, { thread_id: original.nativeThreadId, status: 'paused',
    objective, created_at: 1, tokens_used: 2, time_used_seconds: 3, token_budget: null }, true)
  await check(corrected)
  await check(original)
  await assert.rejects(check({ ...corrected, request: { ...corrected.request, objective: 'Unrelated objective' } }), /original_request_changed/)
  await assert.rejects(check({ ...corrected, request: { ...corrected.request, developerInstructions: 'Unrelated policy' } }), /original_request_changed/)
  await assert.rejects(check({ ...corrected, assignmentId: 'unrelated-assignment' }), /original_request_changed/)
})

test('stopped recovery references reject forged references and damaged retained evidence', rootLane, async t => {
  const f = await fixture(t)
  await applyStoppedParticipantRecovery(f.request)
  const current = (await f.readState()).state.executions[outputId]!
  const forged = structuredClone(current)
  const provenance = forged.closedNativeCustodyRecovery![forged.nativeCustodyId!]!
  provenance.recovery.evidence.payloadSha256 = 'a'.repeat(64)
  await assert.rejects(validateParticipantRecoveryReferences(forged, f.operations, f.results), /evidence|receipt|payload|identity/i)
  await validateParticipantRecoveryReferences(current, f.operations, f.results)
  const evidence = current.closedNativeCustodyRecovery![current.nativeCustodyId!]!.recovery.evidence
  const ownerKey = hash(JSON.stringify([current.participantId, current.executionId, current.nativeThreadId]))
  const evidencePath = path.join(f.runtime, 'participant-results', ownerKey, `${evidence.handle}.json-page`)
  const bytes = await fs.promises.readFile(evidencePath)
  bytes[bytes.length - 1] = bytes[bytes.length - 1]! ^ 1
  await fs.promises.writeFile(evidencePath, bytes)
  await assert.rejects(validateParticipantRecoveryReferences(current, f.operations, f.results), /result|custody|payload|identity|page/i)
})

test('stopped reconciliation retains actual unavailable post-exit diagnostics while rejecting changed custody facts', rootLane, async t => {
  const f = await fixture(t)
  const diagnostics = new Map<string, JsonObject>()
  for (const original of [f.inputExecution, f.outputExecution]) {
    diagnostics.set(original.executionId, { ...structuredClone(asObject(original.lastNativeState!.participant)),
      observedAt: new Date().toISOString(), freshness: 'cached', control: null,
      readErrors: [{ source: 'control', reason: 'original_native_process_exited' }] })
  }
  const updateActual = async (change?: (diagnostic: JsonObject) => void) => {
    await f.store.update(state => {
      for (const [id, diagnostic] of diagnostics) {
        const current = state.executions[id]!
        current.lastNativeState = structuredClone(diagnostic)
        current.phase = 'unknown'
        current.failure = { error_class: 'native_process_exited', outcome: 'unresolved' }
      }
      if (change) change(state.executions[inputId]!.lastNativeState!)
    })
    f.request.participant_index_sha256 = (await f.readState()).participantIndexSha256
    f.after.observed_at = new Date().toISOString()
    f.request.evidence.processes_after = await seal(f.evidenceDirectory, 'after.json', f.after)
  }
  await updateActual()
  assert.equal((await inspectStoppedParticipantRecovery(f.request)).status, 'ready')
  // The preclose status remains the separately sealed, fresh held observation.
  assert.equal(asObject(f.status.result.host.participants.executions[0]!.lastNativeState!.participant).freshness, 'fresh')
  await updateActual(diagnostic => { (diagnostic.commands as JsonObject[])[0]!.exitCode = 17 })
  await assert.rejects(inspectStoppedParticipantRecovery(f.request), /participant_binding_changed/)
  await updateActual(diagnostic => { diagnostic.uncertainInputs = [] })
  await assert.rejects(inspectStoppedParticipantRecovery(f.request), /participant_binding_changed/)
  assert.equal((await readStoppedParticipantRecovery(f.request)).status, 'not_started')
  await updateActual()
  const before = (await f.readState()).state
  assert.equal((await applyStoppedParticipantRecovery(f.request)).status, 'completed')
  const after = (await f.readState()).state
  for (const id of [inputId, outputId]) {
    const execution = after.executions[id]!
    assert.deepEqual(execution.lastNativeState, before.executions[id]!.lastNativeState)
    assert.deepEqual(execution.failure, before.executions[id]!.failure)
    assert.equal(execution.phase, 'unknown')
    assert.equal(execution.lastNativeState!.freshness, 'cached')
    assert.equal(execution.lastNativeState!.control, null)
    await validateParticipantRecoveryReferences(execution, f.operations, f.results)
  }
  assert.equal((await readStoppedParticipantControl(path.join(f.runtime, 'participant-control'),
    { mission_id: f.request.mission_id, release_sha: release, workspace_root: f.request.workspace_root }, pauseId)).operation.state, 'pending')
  assert.equal(f.presentations(), 2)
})

test('uncommitted held native rebind preserves original custody', rootLane, async t => {
  const inputFile = process.env.RH_CONTAINED_JOINED_INPUT
  const config: Record<string, string> | null = inputFile ? JSON.parse(await fs.promises.readFile(inputFile, 'utf8')) : null
  if (inputFile) {
    const stat = await fs.promises.lstat(inputFile)
    assert.ok(stat.isFile() && stat.nlink === 1 && stat.uid === 0 && (stat.mode & 0o077) === 0)
  }
  const root = config?.fixture_root ?? await fs.promises.mkdtemp(path.join(os.tmpdir(), 'rh-held-rebind-'))
  if (!config) t.after(() => fs.promises.rm(root, { recursive: true, force: true }))
  const runtime = config?.runtime_dir ?? path.join(root, 'runtime'), mission = config?.mission_id ?? 'mission-rh'
  const workspace = config?.workspace_root ?? path.join(root, 'workspace'), sha = config?.original_release_sha ?? release
  await fs.promises.mkdir(runtime, { mode: 0o700, recursive: true })
  for (const name of ['participants.json', 'participant-control']) await assert.rejects(fs.promises.stat(path.join(runtime, name)), { code: 'ENOENT' })
  const evidenceDir = path.join(root, 'held-rebind-evidence')
  await fs.promises.mkdir(evidenceDir, { mode: 0o700 })
  const bound = { mission_id: mission, release_sha: sha, workspace_root: workspace }
  const forbidden = async (): Promise<never> => { throw new Error('no active scientific or capacity operation in this fixture') }
  const priorId = randomUUID(), priorBinding = { ...bound, release_sha: hash(sha).slice(0, 40) }
  const prior = new ParticipantControl({ directory: path.join(runtime, 'participant-control'), binding: priorBinding,
    accountBinding: 'fixture', owners: { now: () => new Date(Date.now() - 60000), stop: async () => ({ state: 'completed', result: { status: 'stopped' } }),
      prepareResume: forbidden, prepareRecoverySource: forbidden, reconcileOperation: forbidden, readCapacity: forbidden, readAllowance: forbidden } })
  const firstPause = await prior.execute({ operation: 'pause', operation_id: priorId, binding: priorBinding,
    input: { reason: 'operator', detail: 'Preserve original Goal across releases.' } })
  assert.equal(firstPause.state, 'completed')
  await prior.close()
  const control = new ParticipantControl({ directory: path.join(runtime, 'participant-control'), binding: bound,
    accountBinding: 'fixture', owners: { stop: async () => ({ state: 'pending', result: { participant_quiescence: null } }),
      prepareResume: async () => ({ ready: true, result: {} }), prepareRecoverySource: forbidden, reconcileOperation: forbidden,
      readCapacity: forbidden, readAllowance: forbidden } })
  t.after(() => control.close())
  await control.execute({ operation: 'pause', operation_id: pauseId, binding: bound, input: { reason: 'operator', detail: 'Hold original participant.' } })
  const pause = await readStoppedParticipantControl(path.join(runtime, 'participant-control'), bound, pauseId)
  const old = randomUUID(), fresh = randomUUID(), rootExec = execution(root, inputId, inputThread, old)
  rootExec.role = 'role1'; rootExec.assignmentId = null; rootExec.responsibilityId = mission + '.role1'
  rootExec.failure = { outcome: 'unresolved', execution_id: inputId, site: 'recover_native_participant', phase: 'suspended' }
  const lastClose = new Date(Date.now() - 30000).toISOString(), resumeAt = new Date(Date.now() - 20000).toISOString()
  const observedAt = new Date().toISOString()
  const closure = (executionId: string, nativeThreadId: string, custodyId: string) => ({
    executionId, nativeThreadId, custodyId, closedAt: lastClose, commands: [], finalCommandSequence: 0 })
  rootExec.closedNativeCustodies[old] = closure(inputId, inputThread, old)
  const members = Array.from({ length: 4 }, () => ({ threadId: randomUUID(), parentThreadId: inputThread, custodyId: randomUUID(), closed: false }))
  rootExec.nativeHelpers = Object.fromEntries(members.map(member => {
    const prior = randomUUID()
    return [member.threadId, { nativeThreadId: member.threadId, parentThreadId: inputThread, nativeCustodyId: prior, nativeCodeModeCollections: {},
      closedNativeCustodies: { [prior]: closure(inputId, member.threadId, prior) } }]
  }))
  const parked = (id: string, thread: string, custody: string, peer: boolean) => ({
    executionId: id, threadId: thread, mode: peer ? 'turn' : 'goal', freshness: 'fresh', observedAt, readErrors: [],
    lifecycle: peer ? 'suspended' : 'parking', threadStatus: { type: 'idle' }, activeTurnId: null, latestTurn: null,
    goalStatus: peer ? null : 'paused', pendingOwnerOperations: 0, uncertainInputs: [], commands: [],
    commandCoverage: peer ? 'closed_custody' : 'recovered_partial', control: { executionId: id, custodyId: custody, held: true,
      commandSequence: 0, activeInference: 0, waitingInference: 0, activeOwnerOperations: 0, admittedTools: 0, blockedTools: 0,
      familyAdmittedTools: 0, familyActiveInference: 0, familyActiveOwnerOperations: 0, familyWaitingInference: 0,
      admittedToolCalls: [], unresolvedCodeModeExecutions: [], helperGeneration: peer ? 1 : 5,
      helpersCoverage: 'current_family_incarnation', helperMembers: peer ? [] : members } })
  const parentNative = { ...parked(inputId, inputThread, fresh, false), internalHelpers: members.map(member => ({
    ...parked(inputId, member.threadId, member.custodyId, false), internalHelperParentThreadId: inputThread,
    commandCoverage: 'connection_lifetime', goalStatus: null })) }
  rootExec.lastNativeState = { pause_operation_id: pauseId, state: 'retained_execution', participant: parentNative,
    calculations: { status: 'pending', calculations: [], unregistered_pending_commands: [], unresolved_native_helpers: [],
      command_coverage: 'recovered_partial', observed_at: observedAt }, nativeOutputs: { status: 'pending', execution_id: inputId,
      receipts: [], pending: [{ reason: 'native_execution_read_not_current' }] } }
  const peer = execution(root, outputId, outputThread, randomUUID())
  peer.request = { ...peer.request, mode: 'turn' }; peer.phase = 'suspended'; peer.nativeHelpers = {}
  peer.lastNativeState = { pause_operation_id: pauseId, state: 'parked',
    participant: { ...parked(outputId, outputThread, peer.nativeCustodyId!, true), internalHelpers: [] },
    calculations: { status: 'ready', calculations: [], unregistered_pending_commands: [], observed_at: observedAt },
    nativeOutputs: { status: 'ready', execution_id: outputId, receipts: [], pending: [] } }
  const cold = execution(root, randomUUID(), randomUUID(), randomUUID())
  cold.phase = 'completed'; cold.closedNativeCustodies[cold.nativeCustodyId!] = closure(cold.executionId, cold.nativeThreadId!, cold.nativeCustodyId!)
  const executions = [rootExec, peer, cold]
  const results = new ParticipantResultCustody(path.join(runtime, 'participant-results'))
  const operations = new ParticipantOperationCustody(path.join(runtime, 'participant-operations'), results)
  const correction = role1GoalCorrection(rootExec, 'Original Role1 purpose.', rootExec.request.objective)
  await operations.begin(correction.id, binding(rootExec), correction.request)
  await operations.complete(correction.id, binding(rootExec), correction.request, { thread_id: inputThread, status: 'paused',
    objective: rootExec.request.objective, created_at: 100, tokens_used: 712, time_used_seconds: 432, token_budget: null }, true)
  const store = new ParticipantStateStore(path.join(runtime, 'participants.json'), mission)
  await store.load()
  await store.update(state => { state.executions = Object.fromEntries(executions.map(e => [e.executionId, e])) })
  await fs.promises.mkdir(path.join(runtime, 'participant-communications'), { mode: 0o700 })
  const beforeState = await store.readStoppedRecoveryState()
  const sourceFiles = await Promise.all([inputThread, outputThread, ...members.map(member => member.threadId)].map(async thread => {
    const file = path.join(root, 'rollout-' + thread + '.jsonl')
    await fs.promises.writeFile(file, JSON.stringify({ type: 'session_meta', payload: { id: thread } }) + '\n', { mode: 0o600 })
    return file
  }))
  const [parent, independent] = await Promise.all([holder(t, sourceFiles[0]!, sourceFiles.slice(2)), holder(t, sourceFiles[1]!)])
  const unit = { ActiveState: 'deactivating', MainPID: String(parent.child.pid), InvocationID: randomUUID().replaceAll('-', ''),
    ControlGroup: '/system.slice/rh-held-rebind-' + randomUUID() + '.service' }
  const before = { observed_at: new Date().toISOString(), unit, processes: [parent.identity, independent.identity] }
  await Promise.all([parent.close(), independent.close()])
  const after = { observed_at: new Date().toISOString(), unit: { ...unit, ActiveState: 'inactive', MainPID: '0' }, processes: [] }
  const rows = executions.map(e => ({ ...e, requestBindingMetadata: participantRequestBindingMetadata(e.request) }))
  const status = { result: { binding: bound, state: pause.state, host: { participants: { restriction_active: true, stopping: true,
    unresolved_material_custody: [], pending_direction_operations: [], executions: rows } } } }
  const identity = { thread_id: inputThread, epoch_id: inputId, mission_id: mission, operation_id: 'req-9' }
  const base = { identity, incarnation, source_method: 'thread/resume', received_at: resumeAt }
  const observations = { source_binding: sha, observations: [
    { ...base, sequence: 32, phase: 'received', details: { stage: 'request_dispatch' } },
    { ...base, sequence: 79, phase: 'processed', details: { stage: 'request_response' }, caused_by: { incarnation, sequence: 32 } }] }
  const request: StoppedParticipantRecoveryRequest = { schema_version: 'workstation_control.rh_stopped_participant_recovery_request.v1',
    operation_id: 'contained-' + randomUUID(), mission_id: mission, release_sha: sha, workspace_root: workspace, runtime_dir: runtime,
    participant_index_sha256: beforeState.participantIndexSha256, anchor_execution_id: inputId,
    original_pause: { operation_id: pauseId, revision: pause.state.revision, state_sha256: pause.stateSha256, operation_sha256: pause.operationSha256 },
    evidence: { status: await seal(evidenceDir, 'status.json', status), processes_before: await seal(evidenceDir, 'before.json', before),
      processes_after: await seal(evidenceDir, 'after.json', after), observations: await seal(evidenceDir, 'observations.json', observations) },
    held_rebind: { execution_id: inputId, prior_custody_id: old, resumed_custody_id: fresh, resume_request_sequence: 32, resume_response_sequence: 79 },
    input_reconciliations: [], collection_reconciliations: [] }
  assert.equal((await inspectStoppedParticipantRecovery(request)).status, 'ready')
  if (config) {
    const sealed = await seal(evidenceDir, 'request.json', request)
    await seal(root, 'native-input.json', { request_path: sealed.path, request_sha256: sealed.sha256 })
    return
  }
  const otherHistory = structuredClone(request)
  otherHistory.held_rebind!.prior_custody_id = randomUUID()
  await assert.rejects(inspectStoppedParticipantRecovery(otherHistory), /held_rebind_lineage/)
  const unrelatedRPC = structuredClone(observations)
  unrelatedRPC.observations[1]!.identity = { ...identity, epoch_id: outputId }
  await assert.rejects(inspectStoppedParticipantRecovery({ ...request, evidence: { ...request.evidence,
    observations: await seal(evidenceDir, 'wrong-rpc.json', unrelatedRPC) } }), /held_rebind_lineage/)
  const unsafe = structuredClone(status)
  const changed = asObject(unsafe.result.host.participants.executions[0]!.lastNativeState!.participant)
  asObject(asObject((changed.internalHelpers as unknown[])[0]).control).commandSequence = 1
  await assert.rejects(inspectStoppedParticipantRecovery({ ...request, evidence: { ...request.evidence,
    status: await seal(evidenceDir, 'unknown-helper-command.json', unsafe) } }), /participant_binding_changed|held_rebind_lineage/)
  const receipt = await applyStoppedParticipantRecovery(request)
  assert.equal(receipt.status, 'completed'); assert.equal(receipt.participant_quiescence, null)
  const applied = asObject(receipt.receipt)
  assert.equal(asObject(applied.held_rebind).externally_closed_uncommitted_custody_id, fresh)
  const state = (await store.readStoppedRecoveryState()).state
  assert.deepEqual(state.executions[inputId], beforeState.state.executions[inputId])
  assert.deepEqual(state.executions[cold.executionId], beforeState.state.executions[cold.executionId])
  assert.equal(state.executions[outputId]!.closedNativeCustodyRecovery![peer.nativeCustodyId!]!.kind, 'external_containment_reconciled')
  assert.deepEqual(await readStoppedParticipantRecovery(request), receipt)
  await control.execute({ operation: 'resume', operation_id: randomUUID(), binding: bound, input: { pause_operation_ids: [priorId] } })
  const remaining = await readStoppedParticipantControl(path.join(runtime, 'participant-control'), bound, pauseId)
  assert.deepEqual(remaining.state.pauses.map(p => p.operation_id), [pauseId])
  const changedStatus = { result: { ...status.result, state: remaining.state } }
  await assert.rejects(inspectStoppedParticipantRecovery({ ...request, operation_id: 'different-' + randomUUID(),
    participant_index_sha256: (await store.readStoppedRecoveryState()).participantIndexSha256,
    original_pause: { ...request.original_pause, revision: remaining.state.revision, state_sha256: remaining.stateSha256 },
    evidence: { ...request.evidence, status: await seal(evidenceDir, 'without-predecessor.json', changedStatus) } }), /predecessor_hold_missing/)
})

test('stopped native thread before first turn preserves assignment and closes only its empty execution', rootLane, async t => {
  const root = await fs.promises.mkdtemp(path.join(os.tmpdir(), 'bsd-stopped-before-first-turn-'))
  t.after(() => fs.promises.rm(root, { recursive: true, force: true }))
  const runtime = path.join(root, 'runtime'), evidenceDir = path.join(root, 'proof')
  await Promise.all([runtime, evidenceDir].map(dir => fs.promises.mkdir(dir, { mode: 0o700 })))
  const mission = 'mission.example.bsd.fixture1', workspace = path.join(root, 'scientific-store')
  const bound = { mission_id: mission, release_sha: release, workspace_root: workspace }
  const forbidden = async (): Promise<never> => { throw new Error('stopped evidence cannot start or resume work') }
  const control = new ParticipantControl({ directory: path.join(runtime, 'participant-control'), binding: bound,
    accountBinding: 'fixture', owners: { stop: async () => ({ state: 'pending', result: { participant_quiescence: null } }),
      prepareResume: forbidden, prepareRecoverySource: forbidden, reconcileOperation: forbidden, readCapacity: forbidden, readAllowance: forbidden } })
  t.after(() => control.close())
  await control.execute({ operation: 'pause', operation_id: pauseId, binding: bound, input: { reason: 'operator', detail: 'Preserve the active scientific assignment.' } })
  const pause = await readStoppedParticipantControl(path.join(runtime, 'participant-control'), bound, pauseId)
  const worker = execution(root, inputId, inputThread, randomUUID())
  worker.role = 'admitter'; worker.responsibilityId = mission + '.role1'
  worker.request = { ...worker.request, mode: 'turn' }
  worker.formalGrant = { role: 'admitter', assignment_id: worker.assignmentId }
  worker.failure = { site: 'start_native_participant', execution_id: inputId, phase: 'suspending', outcome: 'unresolved', error_class: 'Error' }
  worker.nativeHelpers = {}
  const startAt = new Date(Date.now() - 2000).toISOString(), observedAt = new Date().toISOString()
  worker.createdAt = new Date(Date.now() - 3000).toISOString(); worker.updatedAt = observedAt
  const missing = `thread ${inputThread} is not materialized yet; thread/turns/list is unavailable before first user message`
  const native = { executionId: inputId, threadId: inputThread, mode: 'turn', lifecycle: 'parking', freshness: 'partial', observedAt,
    commandCoverage: 'connection_lifetime', goalStatus: null, latestTurn: null, activeTurnId: null, threadStatus: { type: 'idle' },
    readErrors: [{ source: 'thread', reason: missing }], pendingOwnerOperations: 0, uncertainInputs: [], commands: [], internalHelpers: [],
    control: { executionId: inputId, custodyId: worker.nativeCustodyId, held: true, helperMembers: [], helperGeneration: 1,
      helpersCoverage: 'current_family_incarnation', commandSequence: 0, activeInference: 0, waitingInference: 0, blockedTools: 0,
      activeOwnerOperations: 0, familyAdmittedTools: 0, familyActiveInference: 0, familyWaitingInference: 0, familyActiveOwnerOperations: 0,
      admittedTools: 0, admittedToolCalls: [], unresolvedCodeModeExecutions: [] } }
  worker.lastNativeState = { pause_operation_id: pauseId, state: 'retained_execution', participant: native,
    nativeOutputs: { status: 'pending', execution_id: inputId, receipts: [], pending: [{ reason: 'native_execution_read_not_current' }] },
    calculations: { status: 'pending', calculations: [], unregistered_pending_commands: [], unresolved_native_helpers: [],
      command_coverage: 'connection_lifetime', observed_at: observedAt } }
  const closedPeer = execution(root, outputId, outputThread, randomUUID()); closedPeer.phase = 'completed'
  closedPeer.closedNativeCustodies[closedPeer.nativeCustodyId!] = { custodyId: closedPeer.nativeCustodyId!, executionId: outputId,
    nativeThreadId: outputThread, commands: [], finalCommandSequence: 0, closedAt: startAt }
  const store = new ParticipantStateStore(path.join(runtime, 'participants.json'), mission)
  await store.load(); await store.update(state => { state.executions = { [inputId]: worker, [outputId]: closedPeer } })
  await fs.promises.mkdir(path.join(runtime, 'participant-communications'), { mode: 0o700 })
  const original = await store.readStoppedRecoveryState()
  const rows = [worker, closedPeer].map(value => ({ ...value, requestBindingMetadata: participantRequestBindingMetadata(value.request) }))
  const status = { result: { binding: bound, state: pause.state, host: { participants: { restriction_active: true, stopping: true,
    unresolved_material_custody: [], pending_direction_operations: [], executions: rows } } } }
  await fs.promises.mkdir(worker.workspaceRoot, { recursive: true, mode: 0o700 })
  // Inspect a real host/child pair while the child owns its workspace and has no rollout open.
  const host = spawn(process.execPath, ['-e', `
    const {spawn} = require('node:child_process');
    const worker = spawn(process.execPath, ['-e', "process.stdout.write('ready'); process.stdin.resume()"],
      {cwd: process.argv[1], stdio: ['pipe', 'pipe', 'inherit']});
    worker.stdout.once('data', () => process.stdout.write(String(worker.pid) + '\\n'));
    process.stdin.resume(); process.stdin.once('end', () => worker.stdin.end());
    worker.once('exit', code => process.exit(code));
  `, worker.workspaceRoot], { stdio: ['pipe', 'pipe', 'pipe'] })
  const exit = once(host, 'exit'); t.after(async () => { host.stdin.end(); await exit })
  const [line] = await once(host.stdout, 'data'); const nativePid = Number.parseInt(String(line), 10)
  const inventory = async (pid: number) => {
    const stat = await fs.promises.readFile(`/proc/${pid}/stat`, 'utf8')
    const fields = stat.slice(stat.lastIndexOf(')') + 2).trim().split(/\s+/)
    const directory = `/proc/${pid}/fd`; const names = await fs.promises.readdir(directory)
    const descriptors = await Promise.all(names.map(fd => fs.promises.readlink(`${directory}/${fd}`)))
    assert.equal(descriptors.some(name => /\/rollout-.*\.jsonl$/.test(name)), false)
    return { pid, ppid: Number(fields[1]), start_ticks: Number(fields[19]), canonical_fds: [] }
  }
  const hostProcess = await inventory(host.pid!), nativeProcess = { ...await inventory(nativePid),
    workspace_root: await fs.promises.readlink(`/proc/${nativePid}/cwd`) }
  assert.equal(nativeProcess.ppid, host.pid); assert.equal(nativeProcess.workspace_root, worker.workspaceRoot)
  const unit = { ActiveState: 'deactivating', MainPID: String(host.pid), InvocationID: randomUUID().replaceAll('-', ''),
    ControlGroup: '/system.slice/bsd-stopped-first-turn-' + randomUUID() + '.service' }
  const before = { unit, observed_at: new Date().toISOString(), processes: [hostProcess, nativeProcess] }
  host.stdin.end(); assert.deepEqual(await exit, [0, null])
  const after = { unit: { ...unit, ActiveState: 'inactive', MainPID: '0' }, observed_at: new Date().toISOString(), processes: [] }
  const event = (sequence: number, source_method: string, phase: string, thread: string | null, details: JsonObject,
    caused: number | null = null, rpc: string | null = null): JsonObject => ({ sequence, source_method, phase, incarnation, received_at: startAt,
    identity: { mission_id: mission, epoch_id: inputId, thread_id: thread, root_thread_id: thread, parent_thread_id: null,
      turn_id: null, item_id: null, operation_id: rpc }, details, caused_by: caused === null ? null : { sequence: caused, incarnation } })
  // As in the retained original, the successful thread/start RPC has no thread in its identity.
  // Native ownership and thread/started carry that binding before the first turn is attempted.
  const observations = { source_binding: release, coverage: { scope: 'complete_execution_lifetime', execution_id: inputId,
    native_thread_id: inputThread, incarnation, through_sequence: 12 }, observations: [
    event(1, 'core/boundary/lifecycle', 'processed', null, { stage: 'native_startup' }),
    event(2, 'thread/start', 'received', null, { stage: 'request_dispatch' }, null, 'req-3'),
    event(3, 'thread/start', 'processed', null, { stage: 'request_response' }, 2, 'req-3'),
    event(4, 'core/worker/ownership', 'processed', inputThread, { action: 'registered', child_thread_id: inputThread,
      sender_thread_id: null, depth: 0, status: 'pending' }),
    event(5, 'thread/started', 'received', inputThread, { stage: 'native_receipt' }),
    event(6, 'thread/started', 'processed', inputThread, { stage: 'native_processing' }, 5),
    event(7, 'thread/turns/list', 'received', inputThread, { stage: 'request_dispatch' }, null, 'req-4'),
    event(8, 'thread/turns/list', 'rejected', inputThread, { actual: -32600 }, 7, 'req-4'),
  ] }
  const request: StoppedParticipantRecoveryRequest = { schema_version: 'workstation_control.rh_stopped_participant_recovery_request.v1',
    mission_id: mission, release_sha: release, workspace_root: workspace, runtime_dir: runtime, operation_id: 'unstarted-' + randomUUID(),
    anchor_execution_id: inputId, participant_index_sha256: original.participantIndexSha256,
    original_pause: { operation_id: pauseId, revision: pause.state.revision, state_sha256: pause.stateSha256, operation_sha256: pause.operationSha256 },
    evidence: { status: await seal(evidenceDir, 'status.json', status), processes_before: await seal(evidenceDir, 'before.json', before),
      processes_after: await seal(evidenceDir, 'after.json', after), observations: await seal(evidenceDir, 'observations.json', observations) },
    unstarted_turn: { execution_id: inputId, native_pid: nativePid, start_request_sequence: 2, start_response_sequence: 3 },
    input_reconciliations: [], collection_reconciliations: [] }
  assert.equal((await inspectStoppedParticipantRecovery(request)).status, 'ready')
  for (const method of ['turn/start', 'item/agentMessage/delta', 'thread/managed/input']) {
    const changed = { ...observations, observations: [...observations.observations,
      event(10, method, 'received', inputThread, { stage: 'request_dispatch' }, null, 'req-5')] }
    await assert.rejects(inspectStoppedParticipantRecovery({ ...request, evidence: { ...request.evidence,
      observations: await seal(evidenceDir, 'extra-' + hash(method) + '.json', changed) } }))
  }
  const negative = structuredClone(observations)
  negative.observations[2]!.phase = 'rejected'; negative.observations[2]!.details = { actual: -32600 }
  await assert.rejects(inspectStoppedParticipantRecovery({ ...request, evidence: { ...request.evidence,
    observations: await seal(evidenceDir, 'start-rejected.json', negative) } }))
  const partial = { ...observations, coverage: { ...observations.coverage, scope: 'recent_events' } }
  await assert.rejects(inspectStoppedParticipantRecovery({ ...request, evidence: { ...request.evidence,
    observations: await seal(evidenceDir, 'partial-lifetime.json', partial) } }))
  const busy = structuredClone(status)
  const busyNative = asObject(busy.result.host.participants.executions[0]!.lastNativeState!.participant)
  asObject(busyNative.control).activeInference = 1
  await assert.rejects(inspectStoppedParticipantRecovery({ ...request, evidence: { ...request.evidence,
    status: await seal(evidenceDir, 'inference-in-progress.json', busy) } }))
  const wrongProcess = { ...before, processes: [hostProcess, { ...nativeProcess, workspace_root: closedPeer.workspaceRoot }] }
  await assert.rejects(inspectStoppedParticipantRecovery({ ...request, evidence: { ...request.evidence,
    processes_before: await seal(evidenceDir, 'other-workspace.json', wrongProcess) } }))
  assert.deepEqual(await store.readStoppedRecoveryState(), original)
  const applied = await applyStoppedParticipantRecovery(request)
  assert.equal(applied.status, 'completed'); assert.equal(applied.participant_quiescence, null)
  const state = (await store.readStoppedRecoveryState()).state
  assert.deepEqual(state.executions[outputId], original.state.executions[outputId])
  const changed = state.executions[inputId]!, previous = original.state.executions[inputId]!
  assert.equal(changed.phase, 'failed'); assert.ok(changed.unstartedTurnFailure)
  assert.deepEqual(changed.unstartedTurnFailure, changed.closedNativeCustodyRecovery?.[changed.nativeCustodyId!]?.recovery)
  for (const key of ['request', 'formalGrant', 'assignmentId', 'nativeThreadId', 'nativeCustodyId', 'participantId', 'dispatchId', 'originalOperationId'] as const) {
    assert.deepEqual(changed[key], previous[key], key)
  }
  assert.deepEqual(await readStoppedParticipantRecovery(request), applied)
  assert.deepEqual(await applyStoppedParticipantRecovery(request), applied)
  assert.deepEqual(await readStoppedParticipantControl(path.join(runtime, 'participant-control'), bound, pauseId), pause)
})

test('a former executive requires completed original Goal, pre-submission failure, settled helpers and retired authority', () => {
  const e = execution('/tmp', inputId, inputThread, 'closed-custody')
  e.role = 'executive'; e.phase = 'unknown'; e.assignmentId = null; e.disposition = 'stop'
  const prior = {executionId:inputId,nativeThreadId:inputThread,custodyId:'closed-custody',
    closedAt:'2026-11-17T10:00:00Z',finalCommandSequence:0,commands:[]}
  e.closedNativeCustodies = {'closed-custody':prior}
  e.nativeHelpers = {helper:{nativeThreadId:'helper',parentThreadId:inputThread,nativeCustodyId:'helper-custody',
    nativeCodeModeCollections:{},closedNativeCustodies:{'helper-custody':{...prior,nativeThreadId:'helper',custodyId:'helper-custody'}}}}
  e.failure = {stage:'request_binding',site:'request_binding',execution_id:inputId,recovery_code:'instruction_source_invalid',
    outcome:'unresolved',native_submission_started:false,recovery_required:true,native_boundary_closed:true}
  e.lastNativeState={executionId:inputId,threadId:inputThread,goalStatus:'complete',mode:'goal',lifecycle:'suspended',freshness:'fresh',
    pendingOwnerOperations:0,activeTurnId:null,uncertainInputs:[],control:{executionId:inputId,custodyId:prior.custodyId,held:true}}
  const authority = {participant_id:e.participantId,execution_id:e.executionId,native_thread_id:e.nativeThreadId,
    status:'retired',execution_state:'stopped',goal_status:'complete'}
  const row = (record: ParticipantExecutionRecord): JsonObject => ({...record, requestBindingMetadata:participantRequestBindingMetadata(record.request),
    pending_native_output_collections:[]})
  verifyClosedRetiredPreflight(e,row(e),authority)
  for (const change of [(r: ParticipantExecutionRecord) => {r.phase='completed'}, (r: ParticipantExecutionRecord) => {r.failure!.native_submission_started=true},
    (r: ParticipantExecutionRecord) => {r.lastNativeState!.goalStatus='paused'}, (r: ParticipantExecutionRecord) => {r.nativeHelpers!.helper!.closedNativeCustodies={}},
    (r: ParticipantExecutionRecord) => {r.closedNativeCustodies['closed-custody']!.finalCommandSequence=null}]) {
    const changed=structuredClone(e)
    change(changed)
    assert.throws(() => verifyClosedRetiredPreflight(changed,row(changed),authority),/closed_retired_preflight_unestablished/)
  }
  assert.throws(() => verifyClosedRetiredPreflight(e,row(e),{...authority,status:'active'}),/closed_retired_preflight_unestablished/)
})

test('failed prelaunch command recovery preserves ordinary held and completed families', rootLane, async t => {
  const root = await fs.promises.mkdtemp(path.join(os.tmpdir(), 'bsd-failed-command-master-'))
  t.after(() => fs.promises.rm(root, { recursive: true, force: true }))
  const runtime = path.join(root, 'runtime'), evidenceDir = path.join(root, 'evidence')
  await Promise.all([runtime,evidenceDir].map(dir => fs.promises.mkdir(dir,{mode:0o700})))
  const bound = {mission_id:'mission.example.bsd.fixture1', workspace_root:path.join(root,'store'), release_sha:release}
  const forbidden=async():Promise<never>=>{throw new Error('No live work belongs in a stopped recovery')}
  const control = new ParticipantControl({directory:path.join(runtime,'participant-control'),binding:bound,accountBinding:'fixture',
    owners:{stop:async()=>({state:'pending',result:{participant_quiescence:null}}),
      prepareResume:forbidden,prepareRecoverySource:forbidden,reconcileOperation:forbidden,readCapacity:forbidden,readAllowance:forbidden}})
  t.after(()=>control.close())
  await control.execute({operation:'pause',operation_id:pauseId,binding:bound,input:{reason:'operator',detail:'Keep original research paused.'}})
  const pause = await readStoppedParticipantControl(path.join(runtime,'participant-control'),bound,pauseId)
  const stamp = new Date().toISOString(), turnId = randomUUID(), itemId = randomUUID()
  const worker = (kind:'failed'|'parked'|'turn'|'goal'|'closed') => {
    const e = execution(root,randomUUID(),randomUUID(),randomUUID())
    e.nativeHelpers = {}; e.responsibilityId = bound.mission_id + '.role1'
    e.phase = kind==='failed' ? 'suspending' : kind==='parked' ? 'suspended' : 'completed'
    e.request = {...e.request,mode:kind==='goal'||kind==='parked' ? 'goal' : 'turn'}
    const failed = {turnId,itemId,processId:null,status:'failed',exitCode:-1,descendantStatus:'unestablished'}
    const native = {executionId:e.executionId,threadId:e.nativeThreadId,mode:e.request.mode,threadStatus:{type:'idle'},
      freshness:'fresh',observedAt:stamp,readErrors:[],uncertainInputs:[],commands:kind==='failed' ? [failed] : [],
      pendingOwnerOperations:0,activeTurnId:null,goalStatus:e.request.mode==='goal' ? kind==='parked' ? 'paused':'complete':null,
      latestTurn:{id:turnId,status:'completed'},commandCoverage:'connection_lifetime',lifecycle:kind==='failed'?'parking':'suspended',
      internalHelpers:[],control:{executionId:e.executionId,custodyId:e.nativeCustodyId,held:true,admittedTools:0,admittedToolCalls:[],
        activeInference:0,waitingInference:0,blockedTools:0,activeOwnerOperations:0,commandSequence:0,unresolvedCodeModeExecutions:[],
        helpersCoverage:'current_family_incarnation',helperGeneration:0,helperMembers:[],familyAdmittedTools:0,familyActiveInference:0,
        familyWaitingInference:0,familyActiveOwnerOperations:0}}
    e.lastNativeState = e.phase==='completed' ? native : { participant:native,pause_operation_id:pauseId,
      state:kind==='failed'?'retained_execution':'parked',
      nativeOutputs:{execution_id:e.executionId,status:'ready',pending:[],receipts:[]},
      calculations:{observed_at:stamp,status:kind==='failed'?'pending':'ready',command_coverage:native.commandCoverage,calculations:[],unresolved_native_helpers:[],
        unregistered_pending_commands:kind==='failed'?[{nativeThreadId:e.nativeThreadId,...failed}]:[]}}
    if (kind==='closed') e.closedNativeCustodies[e.nativeCustodyId!] = {executionId:e.executionId,nativeThreadId:e.nativeThreadId!,
      custodyId:e.nativeCustodyId!,commands:[],finalCommandSequence:0,closedAt:stamp}
    return e
  }
  const anchor=worker('failed'), retained=worker('closed'), families=[anchor,worker('parked'),worker('turn'),worker('goal'),retained]
  const store=new ParticipantStateStore(path.join(runtime,'participants.json'),bound.mission_id)
  await store.load(); await store.update(s=>{s.executions=Object.fromEntries(families.map(e=>[e.executionId,e]))})
  await fs.promises.mkdir(path.join(runtime,'participant-communications'),{mode:0o700})
  const prior=await store.readStoppedRecoveryState()
  const rows=families.map(e=>({...e,pending_native_output_collections:[],requestBindingMetadata:participantRequestBindingMetadata(e.request)}))
  const status={result:{binding:bound,state:pause.state,host:{participants:{restriction_active:true,stopping:true,
    unresolved_material_custody:[],pending_direction_operations:[],executions:rows}}}}
  const originalLine=JSON.stringify({type:'event_msg',payload:{type:'item_completed',thread_id:anchor.nativeThreadId,turn_id:turnId,
    item:{type:'CommandExecution',id:itemId,cwd:anchor.workspaceRoot,source:'unified_exec_startup',status:'failed',exit_code:-1,
      aggregated_output:'Failed to create unified exec process: Argument list too long (os error 7)',duration:{secs:0,nanos:0},command:['/bin/sh','-c','true']}}})+'\n'
  const paths:string[]=[]
  for (const e of families) {
    await fs.promises.mkdir(e.workspaceRoot,{recursive:true,mode:0o700})
    const file=path.join(evidenceDir,'rollout-'+e.nativeThreadId+'.jsonl')
    if(e!==retained) await fs.promises.writeFile(file,e===anchor?originalLine:'{}\n',{mode:0o600})
    paths.push(e===retained?'':file)
  }
  // The fixture parent and all children exit normally. The residual completed
  // peer has a real process but never opens a rollout in this incarnation.
  const spawnCode = `
    const {spawn}=require('node:child_process');
    const specs=JSON.parse(process.argv[1]);
    const children=specs.map(x=>spawn(process.execPath,['-e',"const fs=require('node:fs');const file=process.argv[1];process.stdout.write(String(file?fs.openSync(file,'r'):-1)+'\\\\n');process.stdin.resume();",x.file],
      {cwd:x.cwd,stdio:['pipe','pipe','inherit']}));
    Promise.all(children.map(p=>new Promise(resolve=>p.stdout.once('data',b=>resolve([p.pid,Number(b)])))))
      .then(values=>{process.stdout.write(JSON.stringify(values)+'\\n');process.stdin.resume();process.stdin.once('end',()=>children.forEach(p=>p.stdin.end()));});
  `
  const host=spawn(process.execPath,['-e',spawnCode,JSON.stringify(families.map((e,i)=>({cwd:e.workspaceRoot,file:paths[i]})))],{stdio:['pipe','pipe','pipe']})
  const exit=once(host,'exit'); t.after(async()=>{host.stdin.end(); await exit})
  const [line]=await once(host.stdout,'data')
  const opened=JSON.parse(String(line)) as Array<[number,number]>
  async function proc(pid:number) {
    const raw=await fs.promises.readFile('/proc/'+pid+'/stat','utf8'), fields=raw.slice(raw.lastIndexOf(')')+2).trim().split(/\s+/)
    return {pid,ppid:Number(fields[1]),start_ticks:Number(fields[19])}
  }
  const processes:JsonObject[]=[{...await proc(host.pid!),canonical_fds:[]}]
  for (const [i,[pid,fd]] of opened.entries()) {
    const files:JsonObject[]=[]
    if (fd>=0) {
      const name=await fs.promises.readlink('/proc/'+pid+'/fd/'+fd)
      assert.equal(name,paths[i])
      const stat=await fs.promises.stat(name);files.push({fd,path:name,device:stat.dev,inode:stat.ino,bytes:stat.size})
    }
    processes.push({...await proc(pid),workspace_root:await fs.promises.readlink('/proc/'+pid+'/cwd'),canonical_fds:files,
      ...(i===0?{native_runtime:{version:'0.169.0',sha256:'fab71a378a60a57859b1e5dc64381735e14e4a9e54564d257db20e50263cfb80',approval_policy:'never',environment:'local'}}:{})})
  }
  const unit={ActiveState:'deactivating',MainPID:String(host.pid),InvocationID:randomUUID().replaceAll('-',''),ControlGroup:'/system.slice/bsd-test-'+randomUUID()+'.service'}
  const before={observed_at:new Date().toISOString(),unit,processes}
  host.stdin.end(); await exit
  const after={observed_at:new Date().toISOString(),unit:{...unit,ActiveState:'inactive',MainPID:'0'},processes:[]}
  const request:StoppedParticipantRecoveryRequest={schema_version:'workstation_control.rh_stopped_participant_recovery_request.v1',...bound,
    runtime_dir:runtime,operation_id:'closed-'+randomUUID(),participant_index_sha256:prior.participantIndexSha256,anchor_execution_id:anchor.executionId,
    original_pause:{operation_id:pauseId,revision:pause.state.revision,state_sha256:pause.stateSha256,operation_sha256:pause.operationSha256},
    input_reconciliations:[],collection_reconciliations:[],failed_command_family:{execution_id:anchor.executionId,native_thread_id:anchor.nativeThreadId!,
      custody_id:anchor.nativeCustodyId!,turn_id:turnId,item_id:itemId,canonical_item:{path:paths[0]!,start_byte:0,end_byte:Buffer.byteLength(originalLine),sha256:hash(originalLine)}},
    evidence:{status:await seal(evidenceDir,'status.json',status),processes_before:await seal(evidenceDir,'before.json',before),
      processes_after:await seal(evidenceDir,'after.json',after),observations:await seal(evidenceDir,'observations.json',{source_binding:release,observations:[]})}}
  const wrong=structuredClone(before); wrong.processes[wrong.processes.length-1]!.canonical_fds=structuredClone(wrong.processes[1]!.canonical_fds)
  await assert.rejects(inspectStoppedParticipantRecovery({...request,evidence:{...request.evidence,processes_before:await seal(evidenceDir,'wrong.json',wrong)}}),/process_ambiguous|terminal_process_present/)
  assert.equal((await inspectStoppedParticipantRecovery(request)).status,'ready')
  const completed=await applyStoppedParticipantRecovery(request)
  assert.equal(completed.status,'completed');assert.equal(completed.participant_quiescence,null)
  const now=(await store.readStoppedRecoveryState()).state
  assert.deepEqual(now.executions[retained.executionId],prior.state.executions[retained.executionId])
  for(const e of families.filter(e=>e!==retained)){
    const current=now.executions[e.executionId]!
    assert.deepEqual(current.lastNativeState,e.lastNativeState);assert.equal(current.phase,e.phase)
    const closed=current.closedNativeCustodies[e.nativeCustodyId!]!
    assert.equal(closed.finalCommandSequence,0)
    if(e===anchor) assert.deepEqual(closed.commands,[{itemId,turnId,status:'failed',exitCode:-1,processId:null,descendantStatus:'settled'}])
  }
  assert.deepEqual(await applyStoppedParticipantRecovery(request),completed)
})

test('held guest reboot inspects, applies, replays, and admits the same original participant without completing the pending operator pause',rootLane,async t=>{
  const root=await fs.promises.mkdtemp(path.join(os.tmpdir(),'bsd-guest-reboot-'))
  t.after(()=>fs.promises.rm(root,{recursive:true,force:true}))
  const runtime=path.join(root,'runtime'), mission='mission.fixture', workspace=path.join(root,'store')
  const bound={mission_id:mission,release_sha:release,workspace_root:workspace}
  const original=execution(root,inputId,inputThread,'boot-test-custody')
  original.nativeHelpers={}
  const when=new Date().toISOString(), row=historicalSnapshot(original,[],when), native=asObject(row.participant)
  Object.assign(row,{execution_id:inputId,state:'parked',nativeOutputs:{status:'ready',execution_id:inputId,pending:[]}})
  Object.assign(asObject(row.calculations),{unresolved_native_helpers:[]})
  Object.assign(native,{lifecycle:'suspended',goalStatus:'usageLimited',internalHelpers:[]})
  Object.assign(asObject(native.control),{helperMembers:[],helpersCoverage:'current_family_incarnation',helperGeneration:0,
    familyAdmittedTools:0,familyActiveInference:0,familyActiveOwnerOperations:0,familyWaitingInference:1})
  original.lastNativeState=native
  const store=new ParticipantStateStore(path.join(runtime,'participants.json'),mission)
  await store.load();await store.update(state=>{state.executions[inputId]=original})
  await fs.promises.mkdir(path.join(runtime,'participant-communications'),{mode:0o700})
  const { ParticipantDirectionCustody }=await import('./participant-directions.js')
  const directions=new ParticipantDirectionCustody(path.join(runtime,'participant-directions'),mission)
  await directions.pending()
  const prohibited=async():Promise<never>=>{ throw Error('fixture must remain held') }
  const control=new ParticipantControl({directory:path.join(runtime,'participant-control'),binding:bound,accountBinding:'same',owners:{
    stop:async()=>({state:'pending',result:{status:'pending',participants:{participants:[row]},recovery:{status:'ready'}}}),
    readCapacity:prohibited,readAllowance:prohibited,reconcileOperation:prohibited,prepareRecoverySource:prohibited,prepareResume:prohibited}})
  await control.execute({operation:'pause',operation_id:pauseId,binding:bound,input:{reason:'operator',detail:'Power off guest.'}})
  const pause=await readStoppedParticipantControl(path.join(runtime,'participant-control'),bound,pauseId)
  const n=Date.parse(pause.operation.updated_at)
  const newboot=(await fs.promises.readFile('/proc/sys/kernel/random/boot_id','utf8')).trim().replaceAll('-','')
  const machine=(await fs.promises.readFile('/etc/machine-id','utf8')).trim(),oldboot=randomUUID().replaceAll('-',''),inv=randomUUID().replaceAll('-','')
  const file=path.join(root,'rollout-fixture-'+inputThread+'.jsonl');await fs.promises.writeFile(file,'fixture original\n')
  const st=await fs.promises.lstat(file)
  const shutdown=await seal(root,'protected.json',{mission, workspace, release,original_stop:pauseId,host_main_pid:77,invocation:inv,
    time_utc:new Date(n+1000).toISOString(),ordinary_participant_stop:'pending',recovery_sources:'ready',parked_worker_families:1,pending_calculations_verified_exited:0})
  const kernel=await seal(root,'kernel.json',{schema:'workstation_control.rh_stopped_guest_reboot.v1',old_boot_id:oldboot,new_boot_id:newboot,machine_id:machine,
    hostname:os.hostname(),main_pid:0,cgroup_empty:true,later_unit_invocations:0,service_active:'inactive',unit:'vector-mosaic-rh-mission.service',
    new_boot_started_at:new Date(n+3000).toISOString(),observed_at:new Date(n+4000).toISOString(),original_stop_sha256:pause.operationSha256,
    journal_main_exit:{_BOOT_ID:oldboot,_MACHINE_ID:machine,_PID:'1',UNIT:'vector-mosaic-rh-mission.service',INVOCATION_ID:inv,
      MESSAGE_ID:'98e322203f7a4ed290d09fe03c09fe15',EXIT_CODE:'killed',EXIT_STATUS:'9',__REALTIME_TIMESTAMP:String((n+2000)*1000)},
    native_sources:[{execution_id:inputId,thread_id:inputThread,cwd:original.workspaceRoot,path:file,device:st.dev,inode:st.ino,bytes:st.size}]})
  const request: RebootedParkedRecoveryRequest={schema_version:'workstation_control.rh_stopped_participant_recovery_request.v1',operation_id:'rebooted-held',...bound,runtime_dir:runtime,
    participant_index_sha256:(await store.readStoppedRecoveryState()).participantIndexSha256,anchor_execution_id:inputId,input_reconciliations:[],collection_reconciliations:[],
    original_pause:{operation_id:pauseId,state_sha256:pause.stateSha256,operation_sha256:pause.operationSha256,revision:pause.state.revision},rebooted_parked:{shutdown,kernel}}
  const inspected=await inspectStoppedParticipantRecovery(request)
  assert.deepEqual(inspected.recovered_execution_ids,[inputId])
  assert.equal((await store.readStoppedRecoveryState()).participantIndexSha256,request.participant_index_sha256)
  const applied=await applyStoppedParticipantRecovery(request)
  assert.equal(applied.status,'completed')
  assert.deepEqual(await applyStoppedParticipantRecovery(request),applied)
  const current=(await store.readStoppedRecoveryState()).state.executions[inputId]!
  assert.equal(current.closedNativeCustodies[original.nativeCustodyId!]!.finalCommandSequence,1)
  const results=new ParticipantResultCustody(path.join(runtime,'participant-results'))
  await validateParticipantRecoveryReferences(current,new ParticipantOperationCustody(path.join(runtime,'participant-operations'),results),results)
  assert.equal((await readStoppedParticipantControl(path.join(runtime,'participant-control'),bound,pauseId)).operationSha256,pause.operationSha256)
})

/** A real, disposable systemd service owns the fixture processes and rollout FDs. Only the
 * scientific/native records are fixtures. The separate scope witness is read from the kernel. */
async function observeTerminatedFixtureFamilies(root: string, owners: { workspace: string; files: string[] }[]) {
  const unit = 'bsd-helper-closure-test-' + randomUUID() + '.service'
  const unitPath = path.join('/run/systemd/system', unit)
  const collector = fileURLToPath(new URL('../../../ops/rh_stopped_command_scope.py', import.meta.url))
  const script = path.join(root, 'hold.py'), stop = path.join(root, 'finish')
  const config = path.join(root, 'files.json')
  const systemctl = (...args: string[]) => execFileSync('/usr/bin/systemctl', args, { encoding: 'utf8', timeout: 15_000 })
  const collect = (phase: string) => JSON.parse(execFileSync('/usr/bin/python3',
    ['-I', '-B', collector, phase, '--unit', unit], { encoding: 'utf8' })) as JsonObject
  await fs.promises.writeFile(config, JSON.stringify(owners), { mode: 0o444 })
  await fs.promises.writeFile(script, [
    'import sys, os, json, signal, subprocess, time',
    'from pathlib import Path',
    'signal.signal(signal.SIGTERM, lambda *args: None)',
    'if sys.argv[1] == "holder":',
    '    handles = [open(f, "rb") for f in json.loads(sys.argv[3])]',
    '    while not Path(sys.argv[2]).exists(): time.sleep(.02)',
    'else:',
    '    workers = [subprocess.Popen([sys.executable, "-I", "-B", __file__, "holder", sys.argv[2], json.dumps(v["files"])], cwd=v["workspace"]) for v in json.loads(Path(sys.argv[1]).read_text())]',
    '    for worker in workers: worker.wait()',
  ].join('\n') + '\n', { mode: 0o444 })
  await fs.promises.writeFile(unitPath, [
    '[Unit]', 'Description=Isolated BSD stopped-recovery fixture',
    '[Service]', 'Type=exec', 'User=build-user', 'NoNewPrivileges=yes', 'CapabilityBoundingSet=',
    'Delegate=no', 'KillMode=control-group', 'TimeoutStopSec=20',
    'ExecStart=/usr/bin/python3 -I -B ' + script + ' ' + config + ' ' + stop,
  ].join('\n') + '\n', { mode: 0o644, flag: 'wx' })
  try {
    systemctl('daemon-reload')
    systemctl('start', unit)
    const main = Number(systemctl('show', unit, '-p', 'MainPID', '--value').trim())
    const pending = new Set(owners.flatMap(owner => owner.files))
    const processes: JsonObject[] = []
    const deadline = Date.now() + 10_000
    while (pending.size && Date.now() < deadline) {
      processes.length = 0
      const children = (await fs.promises.readFile('/proc/' + main + '/task/' + main + '/children', 'utf8')).trim()
      for (const pid of [main, ...(children ? children.split(/\s+/).map(Number) : [])]) {
        const raw = await fs.promises.readFile('/proc/' + pid + '/stat', 'utf8')
        const stat = raw.slice(raw.lastIndexOf(')') + 2).split(/\s+/)
        const workspace = await fs.promises.readlink('/proc/' + pid + '/cwd')
        const owner = owners.find(item => item.workspace === workspace)
        const files: JsonObject[] = []
        for (const fd of await fs.promises.readdir('/proc/' + pid + '/fd')) {
          const handle = '/proc/' + pid + '/fd/' + fd
          const target = await fs.promises.readlink(handle).catch(() => '')
          if (!owner?.files.includes(target)) continue
          const f = await fs.promises.stat(handle)
          files.push({ fd: Number(fd), path: target, device: f.dev, inode: f.ino, bytes: f.size })
          pending.delete(target)
        }
        processes.push({ pid, ppid: Number(stat[1]), start_ticks: Number(stat[19]), canonical_fds: files,
          ...(owner ? { workspace_root: workspace, native_runtime: { version: '0.169.0', approval_policy: 'never',
            environment: 'local', sha256: 'fab71a378a60a57859b1e5dc64381735e14e4a9e54564d257db20e50263cfb80' } } : {}) })
      }
      if (pending.size) await new Promise(resolve => setTimeout(resolve, 25))
    }
    assert.deepEqual([...pending], [])
    systemctl('stop', '--no-block', unit)
    const first = collect('before')
    assert.equal(asObject(first.unit).ActiveState, 'deactivating')
    const before = { observed_at: first.observed_at, unit: first.unit, processes }
    await fs.promises.writeFile(stop, '', { mode: 0o444 })
    systemctl('stop', unit)
    const last = collect('after')
    const after = { observed_at: last.observed_at, unit: last.unit, processes: [] }
    return { before, after, scope: { schema: 'workstation_control.command_scope_closure.v1', before: first, after: last } }
  } finally {
    await fs.promises.writeFile(stop, '', { mode: 0o444 })
    try { systemctl('stop', unit) } finally {
      await fs.promises.unlink(unitPath)
      systemctl('daemon-reload')
    }
  }
}

test('contained helper command preserves both native outcomes and admits only independently closed custody', {
  skip: rootLane.skip || (os.hostname() !== 'staging.example.invalid' && 'requires the isolated staging systemd host'),
}, async t => {
  const root = await fs.promises.mkdtemp(path.join(os.tmpdir(), 'bsd-helper-closure-'))
  t.after(() => fs.promises.rm(root, { recursive: true, force: true }))
  await fs.promises.chmod(root, 0o755)
  const runtime = path.join(root, 'runtime')
  const bound = { mission_id: 'mission.example.bsd.fixture1', workspace_root: path.join(root,'store'), release_sha: release }
  const anchor = execution(root, randomUUID(), randomUUID(), randomUUID())
  const peer = execution(root, randomUUID(), randomUUID(), randomUUID())
  const helperId = randomUUID(), waitingId = randomUUID(), helperCustody = randomUUID(), waitingCustody = randomUUID()
  const members = [[helperId,helperCustody],[waitingId,waitingCustody]].map(([id, custody]) =>
    ({ threadId: id!, custodyId: custody!, parentThreadId: anchor.nativeThreadId!, closed: false }))
  anchor.nativeHelpers = Object.fromEntries(members.map(member => [member.threadId, {
    nativeThreadId: member.threadId, nativeCustodyId: member.custodyId, parentThreadId: member.parentThreadId,
    closedNativeCustodies: {}, nativeCodeModeCollections: {},
  }]))
  peer.nativeHelpers = {}
  peer.phase = 'suspended'
  const when = new Date().toISOString(), turn = randomUUID(), item = 'exec-' + randomUUID(), opaque = '41041'
  const managed = { itemId: item, turnId: turn, processId: opaque, status: 'failed', exitCode: 137, descendantStatus: 'unestablished' }
  function member(ex: ParticipantExecutionRecord, id: string, custody: string, kind: 'anchor'|'offender'|'waiting'|'peer') {
    const helper = kind === 'offender' || kind === 'waiting'
    const waiting = kind === 'waiting', parked = kind === 'peer'
    return { executionId: ex.executionId, threadId: id, mode: helper ? 'turn' : 'goal', observedAt: when, freshness: 'fresh',
      lifecycle: parked ? 'suspended' : 'parking', goalStatus: helper ? null : 'usageLimited',
      threadStatus: { type: waiting ? 'active' : parked ? 'idle' : 'systemError' },
      activeTurnId: waiting ? turn : null, latestTurn: { id: randomUUID(), status: waiting ? 'inProgress' : parked ? 'completed' : 'failed' },
      pendingOwnerOperations: 0, uncertainInputs: [], readErrors: [], commandCoverage: 'connection_lifetime',
      commands: kind === 'offender' ? [managed] : [], internalHelpers: [] as JsonObject[],
      ...(helper ? { internalHelperParentThreadId: ex.nativeThreadId } : {}),
      control: { held: true, executionId: ex.executionId, custodyId: custody, commandSequence: kind === 'offender' ? 1 : 0,
        admittedTools: 0, activeInference: 0, activeOwnerOperations: 0, waitingInference: waiting ? 1 : 0,
        blockedTools: waiting ? 1 : 0, admittedToolCalls: [], unresolvedCodeModeExecutions: [], familyAdmittedTools: 0,
        familyActiveInference: 0, familyActiveOwnerOperations: 0, familyWaitingInference: parked ? 0 : 1,
        helperGeneration: parked ? 0 : 2, helpersCoverage: 'current_family_incarnation', helperMembers: parked ? [] : members } }
  }
  const native = member(anchor, anchor.nativeThreadId!, anchor.nativeCustodyId!, 'anchor')
  native.internalHelpers = [member(anchor, helperId, helperCustody, 'offender'), member(anchor, waitingId, waitingCustody, 'waiting')]
  const quotaId = 'quota-' + randomUUID()
  for (const [ex, state] of [[anchor, native], [peer, member(peer, peer.nativeThreadId!, peer.nativeCustodyId!, 'peer')]] as const) {
    const failed = ex === anchor
    ex.lastNativeState = { state: failed ? 'retained_execution' : 'parked', participant: state, pause_operation_id: quotaId,
      nativeOutputs: { execution_id: ex.executionId, status: 'ready', pending: [], receipts: [] },
      calculations: { observed_at: when, command_coverage: 'connection_lifetime', status: failed ? 'pending' : 'ready',
        calculations: [], unresolved_native_helpers: [], unregistered_pending_commands: failed ? [{ nativeThreadId: helperId, ...managed }] : [] } }
    await fs.promises.mkdir(ex.workspaceRoot, { recursive: true, mode: 0o755 })
  }
  const controlDir = path.join(runtime, 'participant-control')
  const forbidden = async (): Promise<never> => { throw new Error('stopped owner cannot start research or check allowance') }
  const control = new ParticipantControl({ directory: controlDir, binding: bound, accountBinding: 'fixture', owners: {
    stop: async () => ({ state: 'pending', result: { participant_quiescence: null } }), prepareResume: forbidden,
    prepareRecoverySource: forbidden, reconcileOperation: forbidden, readCapacity: forbidden, readAllowance: forbidden } })
  t.after(() => control.close())
  await control.recordQuotaSuspension({ operation_id: quotaId, detail: 'Original account hold', evidence: {
    account_binding: 'fixture', observation_id: randomUUID(), observed_at: when, fresh: true, availability: 'unavailable', reset_at: null } })
  await control.execute({ operation: 'pause', operation_id: pauseId, binding: bound,
    input: { reason: 'operator', detail: 'Keep research held across the original service stop.' } })
  const pause = await readStoppedParticipantControl(controlDir, bound, pauseId)
  const statusRows = [anchor, peer].map(ex => ({ ...ex, requestBindingMetadata: participantRequestBindingMetadata(ex.request),
    pending_native_output_collections: [] }))
  const status = { result: { binding: bound, state: pause.state, host: { participants: { restriction_active: true,
    stopping: true, unresolved_material_custody: [], pending_direction_operations: [], executions: statusRows } } } }
  const store = new ParticipantStateStore(path.join(runtime, 'participants.json'), bound.mission_id)
  await store.load()
  await store.update(state => { state.executions = { [anchor.executionId]: anchor, [peer.executionId]: peer } })
  await fs.promises.mkdir(path.join(runtime, 'participant-communications'), { mode: 0o700 })
  const original = await store.readStoppedRecoveryState()
  const line = JSON.stringify({ type: 'event_msg', payload: { type: 'item_completed', thread_id: helperId, turn_id: turn,
    started_at_ms: Date.parse(when)-1891, completed_at_ms: Date.parse(when), item: { type: 'CommandExecution', id: item,
      process_id: opaque, cwd: anchor.workspaceRoot, command: ['/usr/bin/true'], source: 'unified_exec_startup', status: 'failed',
      exit_code: -1, duration: { secs: 1, nanos: 891231497 }, aggregated_output: 'Fixture command refused by the sandbox.' } } }) + '\n'
  const rollout = (id: string) => path.join(root, 'rollout-fixture-' + id + '.jsonl')
  const owners = [{ workspace: anchor.workspaceRoot, files: [anchor.nativeThreadId!, helperId, waitingId].map(rollout) },
    { workspace: peer.workspaceRoot, files: [rollout(peer.nativeThreadId!)] }]
  for (const f of owners.flatMap(o => o.files)) await fs.promises.writeFile(f, f === rollout(helperId) ? line : '{}\n', { mode: 0o444 })
  const { scope, before, after } = await observeTerminatedFixtureFamilies(root, owners)
  const request: StoppedParticipantRecoveryRequest = { schema_version: 'workstation_control.rh_stopped_participant_recovery_request.v1',
    ...bound, runtime_dir: runtime, operation_id: randomUUID(), participant_index_sha256: original.participantIndexSha256,
    anchor_execution_id: anchor.executionId, original_pause: { operation_id: pauseId, revision: pause.state.revision,
      state_sha256: pause.stateSha256, operation_sha256: pause.operationSha256 }, input_reconciliations: [], collection_reconciliations: [],
    contained_helper_command: { execution_id: anchor.executionId, native_thread_id: helperId, custody_id: helperCustody, process_id: opaque,
      turn_id: turn, item_id: item, canonical_item: { path: rollout(helperId), start_byte: 0, end_byte: Buffer.byteLength(line), sha256: hash(line) } },
    evidence: { status: await seal(root,'status.json',status), observations: await seal(root,'observations.json',{ source_binding: release, observations: [] }),
      processes_before: await seal(root,'before.json',before), processes_after: await seal(root,'after.json',after),
      service_scope: await seal(root,'scope.json',scope) } }
  assert.equal((await inspectStoppedParticipantRecovery(request)).status, 'ready')
  assert.equal((await store.readStoppedRecoveryState()).participantIndexSha256, original.participantIndexSha256)
  const applied = await applyStoppedParticipantRecovery(request)
  assert.equal(applied.status, 'completed')
  assert.equal(applied.participant_quiescence, null)
  const closedState = (await store.readStoppedRecoveryState()).state.executions
  const recovered = closedState[anchor.executionId]!
  const helper = recovered.nativeHelpers![helperId]!
  assert.deepEqual(helper.closedNativeCustodies[helperCustody]!.commands, [{ ...managed, descendantStatus: 'settled',
    canonicalStartupFailureSha256: hash(line) }])
  assert.equal(helper.closedNativeCustodies[helperCustody]!.finalCommandSequence, 1)
  for (const ex of [anchor,peer]) {
    assert.deepEqual(closedState[ex.executionId]!.lastNativeState, ex.lastNativeState)
    assert.deepEqual(closedState[ex.executionId]!.request, ex.request)
  }
  assert.equal(await fs.promises.readFile(rollout(helperId), 'utf8'), line)
  assert.deepEqual(await readStoppedParticipantRecovery(request), applied)
  assert.deepEqual(await applyStoppedParticipantRecovery(request), applied)
  assert.deepEqual(await readStoppedParticipantControl(controlDir, bound, pauseId), pause)
})

test('stopped Host crash recovery preserves original dispatch and unknown cut through apply and cold replay', {
  skip: rootLane.skip || !process.env.RH_STAGING_LOCAL_CRASH_SCOPE || !process.env.RH_STAGING_CRASH_DONOR,
}, async t => {
  const root = await fs.promises.mkdtemp(path.join(os.tmpdir(), 'rh-crash-owner-'))
  t.after(() => fs.promises.rm(root,{recursive:true,force:true}))
  const runtime = path.join(root,'runtime'), donor = process.env.RH_STAGING_CRASH_DONOR!
  const physicalSource = JSON.parse(await fs.promises.readFile(process.env.RH_STAGING_LOCAL_CRASH_SCOPE!,'utf8')) as JsonObject
  const physical = verifyStoppedCrashScope(physicalSource)
  const bound = {mission_id:'mission.example.bsd.fixture1',workspace_root:path.join(root,'workspace'),release_sha:path.basename(donor)}
  assert.equal(physical.release_sha,bound.release_sha)
  const ex = execution(root,randomUUID(),randomUUID(),randomUUID())
  const observedAt = String(asObject(physicalSource.maintenance_before).observed_at), quota = 'native-denial:'+hash('stage loss')
  ex.nativeHelpers = {}
  ex.failure = {outcome:'unresolved',execution_id:ex.executionId,phase:'suspending',site:'recover_native_participant',error_class:'Error',
    source_locations:[{module:'codex-thread-core/boundary',line:3866,column:19},{module:'participant-host',line:1168,column:47},
      {module:'participant-host',line:1426,column:33}]}
  ex.lastNativeState = { state:'retained_execution',pause_operation_id:quota,
    participant:{executionId:ex.executionId, threadId:ex.nativeThreadId, mode:'goal',freshness:'fresh',lifecycle:'parking',observedAt,
      threadStatus:{type:'idle'},latestTurn:{id:randomUUID(),status:'interrupted'},activeTurnId:null,pendingOwnerOperations:0,
      uncertainInputs:[],readErrors:[],commands:[],commandCoverage:'recovered_partial',internalHelpers:[],goalStatus:'usageLimited',
      control:{executionId:ex.executionId,custodyId:randomUUID(),helpersCoverage:'current_family_incarnation',helperMembers:[],helperGeneration:0,
        held:true,admittedToolCalls:[],unresolvedCodeModeExecutions:[],admittedTools:0,activeInference:0,activeOwnerOperations:0,
        waitingInference:0,blockedTools:0,familyAdmittedTools:0,familyActiveInference:0,familyActiveOwnerOperations:0,familyWaitingInference:0,commandSequence:0}},
    calculations:{status:'pending',command_coverage:'recovered_partial',observed_at:observedAt,
      unregistered_pending_commands:[],unresolved_native_helpers:[],calculations:[]},
    nativeOutputs:{status:'pending',execution_id:ex.executionId,receipts:[],pending:[{reason:'native_execution_read_not_current'}]}}
  const helperId = randomUUID(), member = {threadId:helperId,parentThreadId:ex.nativeThreadId!,custodyId:randomUUID(),closed:false}
  ex.nativeHelpers[helperId] = {nativeThreadId:helperId,parentThreadId:ex.nativeThreadId!,nativeCustodyId:randomUUID(),closedNativeCustodies:{},nativeCodeModeCollections:{}}
  const rootNative = asObject(ex.lastNativeState.participant), rootControl = asObject(rootNative.control)
  Object.assign(rootControl,{helperGeneration:1,helperMembers:[member]})
  rootNative.internalHelpers = [{...rootNative,threadId:helperId,mode:'turn',goalStatus:null,commandCoverage:'connection_lifetime',
    internalHelperParentThreadId:ex.nativeThreadId,control:{...rootControl,custodyId:member.custodyId}}]
  asObject(ex.lastNativeState.calculations).unresolved_native_helpers = [helperId]
  asObject(ex.lastNativeState.nativeOutputs).pending = [{reason:'native_execution_read_not_current'}, {reason:'native_execution_read_not_current',native_thread_id:helperId}]
  const controlDir = path.join(runtime,'participant-control')
  const forbidden = async (): Promise<never> => { throw new Error('staging recovery cannot run a worker') }
  const control = new ParticipantControl({directory:controlDir,binding:bound,accountBinding:'fixture',owners:{
    stop:async()=>({state:'pending',result:{participant_quiescence:null}}),prepareResume:forbidden,prepareRecoverySource:forbidden,
    reconcileOperation:forbidden,readCapacity:forbidden,readAllowance:forbidden}})
  t.after(()=>control.close())
  await control.recordQuotaSuspension({operation_id:quota,detail:'fixture hold',evidence:{account_binding:'fixture',
    observation_id:randomUUID(),observed_at:observedAt,fresh:true,availability:'unavailable',reset_at:null}})
  await control.execute({operation:'pause',operation_id:pauseId,binding:bound,input:{reason:'operator',detail:'fixture shutdown'}})
  const pause = await readStoppedParticipantControl(controlDir,bound,pauseId)
  const store = new ParticipantStateStore(path.join(runtime,'participants.json'),bound.mission_id)
  await store.load()
  await store.update(state=>{state.executions={[ex.executionId]:ex}})
  await fs.promises.mkdir(path.join(runtime,'participant-communications'),{mode:0o700})
  const { ParticipantDirectionCustody } = await import('./participant-directions.js')
  await new ParticipantDirectionCustody(path.join(runtime,'participant-directions'),bound.mission_id).pending()
  const initial = await store.readStoppedRecoveryState()
  const manifest = await writeCrashMaintenanceFixture(runtime,bound,{boot_id:String(physical.boot_id),
    maintenance_invocation:String(physical.maintenance_invocation)},[{epoch_id:ex.executionId,thread_id:ex.nativeThreadId!}])
  const request = {schema_version:'workstation_control.rh_stopped_participant_recovery_request.v1',...bound,
    runtime_dir:runtime,operation_id:randomUUID(),participant_index_sha256:initial.participantIndexSha256,anchor_execution_id:ex.executionId,
    original_pause:{operation_id:pauseId,revision:pause.state.revision,state_sha256:pause.stateSha256,operation_sha256:pause.operationSha256},
    crashed_service:{...manifest,source_release_root:donor,physical_scope:await seal(root,'scope.json',physicalSource),
      calculation_custody:await seal(root,'calculations.json',{schema_version:'workstation_control.rh_stopped_calculation_evidence.v1',
        mission_id:bound.mission_id,release_sha:bound.release_sha,checks:[]})},input_reconciliations:[],collection_reconciliations:[]}
  const inspected = await inspectStoppedParticipantRecovery(request)
  assert.equal(inspected.status,'ready')
  assert.equal((await store.readStoppedRecoveryState()).participantIndexSha256,initial.participantIndexSha256)
  const interrupt = t.mock.method(ParticipantStateStore.prototype,'reconcileStoppedNativeCustody',async () => {throw new Error('fixture after all pending fences')})
  await assert.rejects(applyStoppedParticipantRecovery(request),/fixture after all pending fences/)
  interrupt.mock.restore()
  assert.equal((await readStoppedParticipantRecovery(request)).status,'pending')
  const pending = (await store.readStoppedRecoveryState()).state.executions[ex.executionId]!.pendingStoppedRecovery!
  const after = await applyStoppedParticipantRecovery(request)
  assert.equal(after.status,'completed')
  assert.deepEqual(await readStoppedParticipantRecovery(request),after)
  assert.deepEqual(await applyStoppedParticipantRecovery(request),after)
  const retained = (await store.readStoppedRecoveryState()).state.executions[ex.executionId]!
  assert.deepEqual(retained.closedNativeCustodyRecovery![ex.nativeCustodyId!]!.recovery,pending)
  const results = new ParticipantResultCustody(path.join(runtime,'participant-results'))
  await validateParticipantRecoveryReferences(retained,new ParticipantOperationCustody(path.join(runtime,'participant-operations'),results),results)
  assert.deepEqual(retained.request,ex.request)
  assert.deepEqual(retained.lastNativeState,ex.lastNativeState)
  assert.equal(retained.nativeThreadId,ex.nativeThreadId)
  assert.equal(retained.closedNativeCustodies[ex.nativeCustodyId!]!.finalCommandSequence,null)
  assert.equal(retained.closedNativeCustodies[ex.nativeCustodyId!]!.lostSession?.evidenceSha256,physical.evidence_sha256)
  assert.equal((await readStoppedParticipantControl(controlDir,bound,pauseId)).stateSha256,pause.stateSha256)
})

test('verifyMaintenanceFamilyBefore validates a parked failed_without_receipt family with empty failed_calculations and rejects tampering', async t => {
  const root = await fs.promises.mkdtemp(path.join(os.tmpdir(), 'rh-parked-failed-preflight-'))
  t.after(() => fs.promises.rm(root, { recursive: true, force: true }))
  const runtimeDir = path.join(root, 'runtime')
  const missionId = 'mission.example.bsd.fixture1'
  const observedAt = '2026-12-01T21:15:00.000Z'
  const execId = randomUUID(), threadId = randomUUID(), custodyId = 'custody-' + randomUUID()
  const ex = execution(root, execId, threadId, custodyId)
  ex.phase = 'suspended'
  ex.nativeHelpers = {}
  await fs.promises.mkdir(ex.workspaceRoot, { recursive: true, mode: 0o755 })
  const rollout = path.join(root, `rollout-2026-12-01T21-00-00-${threadId}.jsonl`)
  await fs.promises.writeFile(rollout, JSON.stringify({ type: 'session_meta', payload: { id: threadId } }) + '\n', { mode: 0o644 })
  const rolloutStat = await fs.promises.stat(rollout)

  const runToken = randomUUID(), turnId = 'turn-' + randomUUID(), itemId = 'item-' + randomUUID(), procId = '51001'
  const plan: CalculationPlan = {
    calculationId: 'failed-without-receipt-one', runToken, purpose: 'Finite local verification',
    command: 'node calc.cjs ' + runToken, cwd: ex.workspaceRoot,
    source: { reference: path.join(ex.workspaceRoot, 'calc.cjs'), identity: 'src-1' },
    parameters: { n: 1 }, inputs: [],
    progress: { reference: path.join(ex.workspaceRoot, 'progress.log'), identity: runToken },
    stop: { action: 'interrupt' },
    qualification: {
      sourceIdentity: 'src-1', evidence: [{ reference: 'fixture', identity: 'fixture' }],
      stoppingMechanism: 'interrupt', resumptionMechanism: 'receipt', repeatedWorkBound: '1 batch', compatibility: 'same',
    },
    stateReceiptPath: path.join(ex.workspaceRoot, 'receipt.json'),
    resume: { owner: 'researcher', instructions: 'resume', needed: [] },
    quotaPolicy: 'finish_local',
  }
  const calcDir = path.join(runtimeDir, 'participant-calculations')
  let launched = false
  const owners: CalculationOwners = {
    async authorizeRegistration() {},
    async readPlanSupport(_c, actualPlan) {
      return { state: 'supported', planDigest: calculationPlanDigest(actualPlan), evidence: { owner: 'fixture' } }
    },
    workspaceRoot: () => ex.workspaceRoot,
    async captureLaunchScope() { return { custodyId, afterCommandSequence: 0 } },
    async authorizeDelivery() {},
    async publishDelivery(_a, _b, publish) { await publish() },
    async findOriginal(actual) {
      return {
        fresh: true, complete: true,
        matches: launched ? [{ target: { ...actual, turnId, itemId, processId: procId }, cwd: ex.workspaceRoot, command: plan.command, sourceCommandMatches: true }] : [],
      }
    },
    async admissionHeld() { return true },
    async publishRegistration(_a, _b, publish) { await publish() },
    async control(_target, operation): Promise<ManagedParticipantCommandOutcome> {
      return {
        executionId: execId, custodyId, operationId: operation.operationId, state: 'completed', reason: null,
        result: {
          itemId, processId: procId, turnId, output: '', totalOutputBytes: 0, omittedOutputBytes: 0,
          outputScope: 'retained_head_tail_snapshot', exited: true, exitCode: 1, controlApplied: false,
          descendantStatus: 'settled', error: null, snapshotMode: 'current', sourceCommandMatches: true,
        },
      }
    },
  }
  const calculations = new ParticipantCalculations({ directory: calcDir, missionId, owners })
  const caller = binding(ex)
  await calculations.register('reg-failed-one', caller, plan)
  launched = true
  const observed = await calculations.stop(execId, plan.calculationId, pauseId)
  assert.equal(observed.state, 'pending')
  const record = (await calculations.read(execId, plan.calculationId))!
  assert.equal(record.observation?.state, 'pending')

  const report = { calculation_id: plan.calculationId, ...record.observation!, state: 'failed_without_receipt' as const }
  const native = {
    executionId: execId, threadId, mode: 'goal', observedAt, freshness: 'fresh', lifecycle: 'suspended',
    goalStatus: 'paused', activeTurnId: null, threadStatus: { type: 'idle' }, latestTurn: { id: turnId, status: 'completed' },
    pendingOwnerOperations: 0, uncertainInputs: [], readErrors: [], commandCoverage: 'connection_lifetime',
    commands: [{ itemId, turnId, processId: procId, status: 'failed', exitCode: 1, descendantStatus: 'settled' }],
    internalHelpers: [],
    control: {
      executionId: execId, custodyId, held: true, helpersCoverage: 'current_family_incarnation', helperGeneration: 0,
      helperMembers: [], familyAdmittedTools: 0, familyActiveInference: 0, familyWaitingInference: 0,
      familyActiveOwnerOperations: 0, admittedTools: 0, blockedTools: 0, waitingInference: 0, activeInference: 0,
      activeOwnerOperations: 0, admittedToolCalls: [], unresolvedCodeModeExecutions: [], commandSequence: 1,
    },
  }
  ex.lastNativeState = {
    state: 'parked', pause_operation_id: pauseId, participant: native,
    calculations: {
      observed_at: observedAt, command_coverage: 'connection_lifetime', status: 'ready',
      calculations: [report], unregistered_pending_commands: [], unresolved_native_helpers: [],
    },
    nativeOutputs: { execution_id: execId, status: 'ready', receipts: [], pending: [] },
  }
  const row: JsonObject = {
    ...ex, lastNativeState: structuredClone(ex.lastNativeState),
    requestBindingMetadata: participantRequestBindingMetadata(ex.request),
    pending_native_output_collections: [], native_helpers: [],
  }
  const before = {
    observed_at: observedAt, unit: { MainPID: '100' },
    processes: [{
      pid: 201, ppid: 100, start_ticks: 777, workspace_root: ex.workspaceRoot,
      canonical_fds: [{ fd: 9, path: rollout, device: rolloutStat.dev, inode: rolloutStat.ino, bytes: rolloutStat.size }],
    }],
  }
  const obligations: MaintenanceObligations = {
    mission_id: missionId, release_sha: release, workspace_root: path.join(root, 'science'), runtime_dir: runtimeDir,
    original_pause: { operation_id: pauseId },
    startup_refusals: [], failed_calculations: [], unavailable_calculations: [],
  }

  const verified = await verifyMaintenanceFamilyBefore(ex, row, before, pauseId, pauseId, obligations, undefined, observedAt)
  assert.deepEqual(verified.open_native_threads, [threadId])

  // A fresh read-only terminal poll UUID in row.lastNativeState still verifies cleanly.
  const repolledRow = structuredClone(row)
  const rowReport = ((asObject(asObject(repolledRow.lastNativeState).calculations).calculations) as JsonObject[])[0]!
  asObject(rowReport.nativeOutcome).operationId = randomUUID()
  const repolledVerified = await verifyMaintenanceFamilyBefore(ex, repolledRow, before, pauseId, pauseId, obligations, undefined, observedAt)
  assert.deepEqual(repolledVerified.open_native_threads, [threadId])

  // Listing an already-parked failed_without_receipt calculation in failed_calculations fails closed.
  await assert.rejects(
    verifyMaintenanceFamilyBefore(ex, row, before, pauseId, pauseId,
      { ...obligations, failed_calculations: [{ execution_id: execId, calculation_id: plan.calculationId }] }, undefined, observedAt),
    /original_calculation_obligation_changed/,
  )

  // Tampering record.observation.state on disk fails closed.
  const recordPath = path.join(calcDir, participantDigest(execId), participantDigest(plan.calculationId) + '.json')
  const originalRaw = await fs.promises.readFile(recordPath, 'utf8')
  const tampered = JSON.parse(originalRaw)
  tampered.observation.state = 'failed_without_receipt'
  await fs.promises.writeFile(recordPath, JSON.stringify(tampered))
  await assert.rejects(
    verifyMaintenanceFamilyBefore(ex, row, before, pauseId, pauseId, obligations, undefined, observedAt),
    /failed_calculation_unconfirmed/,
  )
  await fs.promises.writeFile(recordPath, originalRaw)

  // A present receipt on disk fails closed.
  await fs.promises.writeFile(plan.stateReceiptPath, '{}')
  await assert.rejects(
    verifyMaintenanceFamilyBefore(ex, row, before, pauseId, pauseId, obligations, undefined, observedAt),
    /failed_calculation_unconfirmed/,
  )
})

test('checkCrashPendingDirections verifies admitted zero-execution directions and rejects mismatches', async t => {
  const root = await fs.promises.mkdtemp(path.join(os.tmpdir(), 'rh-crash-directions-'))
  t.after(() => fs.promises.rm(root, { recursive: true, force: true }))
  const missionId = 'mission.example.bsd.fixture1', maintInv = '5d11078709244b5b95d6ff682ef7db70'
  const opId = 'dir-op-1', stopOpId = randomUUID(), receiptDigest = hash('pending-directions')
  const ex = execution(root, randomUUID(), randomUUID(), randomUUID())
  const directions = new ParticipantDirectionCustody(path.join(root, 'participant-directions'), missionId)
  await directions.admit({ operation_id: opId, operation: 'assign_work', input: { task: 'check' } }, binding(ex))
  const planned = await directions.planned(opId, { preflight: { ok: true }, execution_ids: [] })
  const record: JsonObject = {
    schema_version: 'workstation_control.rh_stopped_crash_pending_directions.v1',
    mission_id: missionId,
    release_sha: release,
    pause_id: pauseId,
    invocation_id: maintInv,
    core_checked_at: '2026-12-02T14:20:00.000Z',
    directions: [{
      operation_id: opId, operation: 'assign_work', request_digest: planned.request_digest, core_state: 'no_command_result',
    }],
  }
  const input = {
    missionId, release, pauseId, operationId: stopOpId, receiptDigest,
    maintenanceInvocation: maintInv, physicalObservedAt: '2026-12-02T14:15:10.000Z',
    baselines: [ex], record, directions,
  }
  const decisions = await checkCrashPendingDirections(input)
  assert.equal(decisions.length, 1)
  assert.equal(decisions[0]!.operationId, opId)
  assert.equal(decisions[0]!.evidence.noncommit_established, true)
  assert.equal(decisions[0]!.evidence.closed_writer_invocation, maintInv)

  // Negative checks.
  for (const mutate of [
    (r: JsonObject) => { r.schema_version = 'wrong' },
    (r: JsonObject) => { r.invocation_id = 'a'.repeat(32) },
    (r: JsonObject) => { r.core_checked_at = '2026-12-02T14:10:00.000Z' },
    (r: JsonObject) => { r.directions = [] },
    (r: JsonObject) => { (r.directions as JsonObject[])[0]!.core_state = 'committed' },
    (r: JsonObject) => { (r.directions as JsonObject[])[0]!.request_digest = '0'.repeat(64) },
    (r: JsonObject) => { (r.directions as JsonObject[])[0]!.operation = 'grant_maintenance' },
  ]) {
    const bad = structuredClone(record); mutate(bad)
    await assert.rejects(checkCrashPendingDirections({ ...input, record: bad }), /failed_scheduler_or_direction_unestablished/)
  }
  await assert.rejects(checkCrashPendingDirections({ ...input, baselines: [] }), /failed_scheduler_or_direction_unestablished/)

  // After markNotCommitted, replay succeeds with empty pending index and rejects mismatched evidence.
  await directions.markNotCommitted(opId, decisions[0]!.evidence)
  assert.deepEqual(await directions.readStoppedPendingIds(), [])
  assert.deepEqual(await checkCrashPendingDirections(input), decisions)
  await assert.rejects(checkCrashPendingDirections({ ...input, operationId: randomUUID() }), /failed_scheduler_or_direction_unestablished/)
})

test('cross-boot power-loss crashed_service recovers running/completed executions, operator-only pause, and pending_directions end-to-end', rootLane, async t => {
  const root = await fs.promises.mkdtemp(path.join(os.tmpdir(), 'rh-cross-boot-crash-'))
  t.after(() => fs.promises.rm(root, { recursive: true, force: true }))
  const runtime = path.join(root, 'runtime')
  const donorRelease = '0000000000000000000000000000000000000000'
  const donorRoot = path.join(root, 'releases', donorRelease)
  const boundaryFile = path.join(donorRoot, 'systems/workstation_control/packages/codex-thread-core/dist/boundary.js')
  const hostFile = path.join(donorRoot, 'systems/workstation_control/services/rh-mission-host/dist/participant-host.js')
  await fs.promises.mkdir(path.dirname(boundaryFile), { recursive: true, mode: 0o755 })
  await fs.promises.mkdir(path.dirname(hostFile), { recursive: true, mode: 0o755 })
  await fs.promises.writeFile(boundaryFile, "throw new Error('complete historical custody requires the immediately preceding closed Session and its actual final cut')\n", { mode: 0o644 })
  await fs.promises.writeFile(hostFile, "this.boundaries.get(executionId)?.restoreClosedManagedCustody(threadId, Object.values(execution.closedNativeCustodies), null)\nconst content = await callbacks.onManagedParticipantIdentityMaterialized(identity)\n", { mode: 0o644 })

  const liveBootUuid = (await fs.promises.readFile('/proc/sys/kernel/random/boot_id', 'utf8')).trim()
  const liveBoot = liveBootUuid.replaceAll('-', '')
  const liveMachine = (await fs.promises.readFile('/etc/machine-id', 'utf8')).trim()
  const originalBoot = liveBoot.startsWith('a') ? 'b' + liveBoot.slice(1) : 'a' + liveBoot.slice(1)
  const originalInv = 'f19b38bc3e5d4a37b401a40fa8c46306'
  const maintInv = '5d11078709244b5b95d6ff682ef7db70'
  const unitName = 'vector-mosaic-rh-mission.service'
  const cgroupPath = '/system.slice/' + unitName
  const liveCgroupPath = '/sys/fs/cgroup' + cgroupPath
  let cgroupDevice = 29, cgroupInode = 999
  try {
    const st = await fs.promises.stat(liveCgroupPath)
    cgroupDevice = st.dev; cgroupInode = st.ino
  } catch (err) {
    if ((err as NodeJS.ErrnoException).code !== 'ENOENT') throw err
  }
  const rootPerm = { directory: { uid: 0, gid: 0, mode: 0o555 }, procs: { uid: 0, gid: 0, mode: 0o644 }, threads: { uid: 0, gid: 0, mode: 0o644 } }
  const observedAt = '2026-12-02T14:15:00.000Z', afterAt = '2026-12-02T14:15:10.000Z'
  const ev = (boot: string, inv: string, msg: string, mono: number, rt: number, extra: JsonObject = {}): JsonObject => ({
    _BOOT_ID: boot, _MACHINE_ID: liveMachine, _PID: '1', UNIT: unitName, INVOCATION_ID: inv, MESSAGE_ID: msg,
    __MONOTONIC_TIMESTAMP: String(mono), __REALTIME_TIMESTAMP: String(rt), ...extra,
  })
  const physicalSource: JsonObject = {
    schema: 'workstation_control.rh_stopped_crash_scope.v1', unit: unitName,
    original_invocation: originalInv, original_boot_id: originalBoot, original_release_sha: donorRelease,
    original_events: [
      ev(originalBoot, originalInv, '7d4958e842da4a758f6c1cdc7b36dcc5', 1_000_000, 1_796_210_000_000_000, { JOB_TYPE: 'start' }),
      ev(originalBoot, originalInv, '39f53479d3a045ac8e11786248231fbf', 1_500_000, 1_796_210_000_500_000, { JOB_TYPE: 'start', JOB_RESULT: 'done' }),
    ],
    maintenance_before: {
      phase: 'before', machine_id: liveMachine, boot_id: liveBootUuid, monotonic_usec: 20_000_000, observed_at: observedAt,
      principal_uid: 999, cgroup_path: cgroupPath,
      migration_permissions: [{ path: '/', ...rootPerm }, { path: '/system.slice', ...rootPerm }, { path: cgroupPath, ...rootPerm }],
      unit: { Id: unitName, MainPID: '4200', ExecMainPID: '4200', ExecMainStartTimestampMonotonic: '11500000',
        ActiveState: 'deactivating', InvocationID: maintInv, ControlGroup: cgroupPath, Delegate: 'no', User: 'research-user', KillMode: 'control-group' },
      hierarchy: { device: cgroupDevice, inode: cgroupInode, populated: 1, nodes: [{ path: cgroupPath, pids: [4200],
        members: [{ pid: 4200, start_ticks: 1150, uid: [999, 999, 999, 999], effective_caps: '0'.repeat(16), permitted_caps: '0'.repeat(16), ambient_caps: '0'.repeat(16), cgroup: cgroupPath }] }] },
    },
    maintenance_after: {
      phase: 'after', machine_id: liveMachine, boot_id: liveBootUuid, monotonic_usec: 30_000_000, observed_at: afterAt,
      principal_uid: 999, cgroup_path: cgroupPath,
      migration_permissions: [{ path: '/', ...rootPerm }, { path: '/system.slice', ...rootPerm }],
      unit: { Id: unitName, MainPID: '0', ExecMainPID: '4200', ExecMainStartTimestampMonotonic: '11500000',
        ActiveState: 'failed', InvocationID: maintInv, ControlGroup: '', Delegate: 'no', User: 'research-user', KillMode: 'control-group' },
      hierarchy: null,
    },
    clock_ticks_per_second: 100, machine_id: liveMachine, boot_id: liveBoot,
    journal_invocations: [maintInv, originalInv],
    manager_events: [
      ev(liveBoot, maintInv, '7d4958e842da4a758f6c1cdc7b36dcc5', 10_000_000, 1_796_220_000_000_000, { JOB_TYPE: 'start' }),
      ev(liveBoot, maintInv, '39f53479d3a045ac8e11786248231fbf', 12_000_000, 1_796_220_002_000_000, { JOB_TYPE: 'start', JOB_RESULT: 'done' }),
      ev(liveBoot, maintInv, 'de5b426a63be47a7b6ac3eaac82e2f6f', 18_000_000, 1_796_220_008_000_000, { JOB_TYPE: 'stop' }),
      ev(liveBoot, maintInv, '98e322203f7a4ed290d09fe03c09fe15', 22_000_000, 1_796_220_012_000_000, { COMMAND: 'ExecStart', EXIT_CODE: 'killed', EXIT_STATUS: '9' }),
      ev(liveBoot, maintInv, 'd9b373ed55a64feb8242e02dbe79a49c', 23_000_000, 1_796_220_013_000_000, { UNIT_RESULT: 'signal' }),
      ev(liveBoot, maintInv, '9d1aaa27d60140bd96365438aad20286', 24_000_000, 1_796_220_014_000_000, { JOB_TYPE: 'stop', JOB_RESULT: 'done' }),
    ],
    journal_observed_monotonic_usec: 31_000_000,
  }
  const bound = { mission_id: 'mission.example.bsd.fixture1', workspace_root: path.join(root, 'workspace'), release_sha: donorRelease }
  const makeRetainedExec = (failurePhase: 'running' | 'completed', goalStatus: 'paused' | 'complete') => {
    const ex = execution(root, randomUUID(), randomUUID(), randomUUID())
    ex.nativeHelpers = {}
    ex.failure = { outcome: 'unresolved', execution_id: ex.executionId, phase: failurePhase, site: 'recover_native_participant', error_class: 'Error',
      source_locations: [{ module: 'codex-thread-core/boundary', line: 1, column: 1 }, { module: 'participant-host', line: 1, column: 1 }, { module: 'participant-host', line: 2, column: 1 }] }
    ex.lastNativeState = {
      state: 'retained_execution', pause_operation_id: pauseId,
      participant: { executionId: ex.executionId, threadId: ex.nativeThreadId, mode: 'goal', freshness: 'fresh', lifecycle: 'parking', observedAt,
        threadStatus: { type: 'idle' }, latestTurn: { id: randomUUID(), status: 'completed' }, activeTurnId: null, pendingOwnerOperations: 0,
        uncertainInputs: [], readErrors: [], commands: [], commandCoverage: 'recovered_partial', internalHelpers: [], goalStatus,
        control: { executionId: ex.executionId, custodyId: randomUUID(), helpersCoverage: 'current_family_incarnation', helperMembers: [], helperGeneration: 0,
          held: true, admittedToolCalls: [], unresolvedCodeModeExecutions: [], admittedTools: 0, activeInference: 0, activeOwnerOperations: 0,
          waitingInference: 0, blockedTools: 0, familyAdmittedTools: 0, familyActiveInference: 0, familyActiveOwnerOperations: 0, familyWaitingInference: 0, commandSequence: 0 } },
      calculations: { status: 'pending', command_coverage: 'recovered_partial', observed_at: observedAt,
        unregistered_pending_commands: [], unresolved_native_helpers: [], calculations: [] },
      nativeOutputs: { status: 'pending', execution_id: ex.executionId, receipts: [], pending: [{ reason: 'native_execution_read_not_current' }] },
    }
    return ex
  }
  const runningEx = makeRetainedExec('running', 'paused')
  const completedEx = makeRetainedExec('completed', 'complete')

  // Operator pause ONLY (0 quota pauses).
  const controlDir = path.join(runtime, 'participant-control')
  const forbidden = async (): Promise<never> => { throw new Error('staging recovery cannot run a worker') }
  const control = new ParticipantControl({ directory: controlDir, binding: bound, accountBinding: 'fixture', owners: {
    stop: async () => ({ state: 'pending', result: { participant_quiescence: null } }), prepareResume: forbidden, prepareRecoverySource: forbidden,
    reconcileOperation: forbidden, readCapacity: forbidden, readAllowance: forbidden } })
  t.after(() => control.close())
  await control.execute({ operation: 'pause', operation_id: pauseId, binding: bound, input: { reason: 'operator', detail: 'Post-outage operator hold' } })
  const pause = await readStoppedParticipantControl(controlDir, bound, pauseId)
  const store = new ParticipantStateStore(path.join(runtime, 'participants.json'), bound.mission_id)
  await store.load()
  await store.update(state => { state.executions = { [runningEx.executionId]: runningEx, [completedEx.executionId]: completedEx } })
  await fs.promises.mkdir(path.join(runtime, 'participant-communications'), { mode: 0o700 })

  // One pending zero-execution assign_work direction.
  const dirOpId = 'pending-dir-' + randomUUID()
  const directions = new ParticipantDirectionCustody(path.join(runtime, 'participant-directions'), bound.mission_id)
  await directions.admit({ operation_id: dirOpId, operation: 'assign_work', input: { task: 'uncommitted' } }, binding(runningEx))
  const plannedDir = await directions.planned(dirOpId, { preflight: { ok: true }, execution_ids: [] })

  const initial = await store.readStoppedRecoveryState()
  const manifest = await writeCrashMaintenanceFixture(runtime, bound, { boot_id: liveBootUuid, maintenance_invocation: maintInv },
    [{ epoch_id: runningEx.executionId, thread_id: runningEx.nativeThreadId! }, { epoch_id: completedEx.executionId, thread_id: completedEx.nativeThreadId! }])

  const baseCrash = {
    ...manifest, source_release_root: donorRoot,
    physical_scope: await seal(root, 'cross-scope.json', physicalSource),
    calculation_custody: await seal(root, 'cross-calcs.json', {
      schema_version: 'workstation_control.rh_stopped_calculation_evidence.v1', mission_id: bound.mission_id, release_sha: bound.release_sha, checks: [],
    }),
  }
  const baseRequest = {
    schema_version: 'workstation_control.rh_stopped_participant_recovery_request.v1', ...bound,
    runtime_dir: runtime, operation_id: randomUUID(), participant_index_sha256: initial.participantIndexSha256,
    anchor_execution_id: runningEx.executionId,
    original_pause: { operation_id: pauseId, revision: pause.state.revision, state_sha256: pause.stateSha256, operation_sha256: pause.operationSha256 },
    crashed_service: baseCrash, input_reconciliations: [], collection_reconciliations: [],
  }
  // Without pending_directions, pending direction blocks recovery.
  await assert.rejects(inspectStoppedParticipantRecovery(baseRequest), /crash_direction_or_material_unsettled/)

  const pendingDirRef = await seal(root, 'pending-dirs.json', {
    schema_version: 'workstation_control.rh_stopped_crash_pending_directions.v1',
    mission_id: bound.mission_id, release_sha: bound.release_sha, pause_id: pauseId,
    invocation_id: maintInv, core_checked_at: '2026-12-02T14:20:00.000Z',
    directions: [{ operation_id: dirOpId, operation: 'assign_work', request_digest: plannedDir.request_digest, core_state: 'no_command_result' }],
  })
  const request = { ...baseRequest, crashed_service: { ...baseCrash, pending_directions: pendingDirRef } }

  const inspected = await inspectStoppedParticipantRecovery(request)
  assert.equal(inspected.status, 'ready')
  assert.deepEqual(inspected.uncommitted_direction_ids, [dirOpId])
  assert.deepEqual(await directions.readStoppedPendingIds(), [dirOpId])

  const applied = await applyStoppedParticipantRecovery(request)
  assert.equal(applied.status, 'completed')
  assert.deepEqual(asObject(applied.receipt).uncommitted_direction_ids, [dirOpId])
  const freshDirections = new ParticipantDirectionCustody(path.join(runtime, 'participant-directions'), bound.mission_id)
  assert.deepEqual(await freshDirections.readStoppedPendingIds(), [])
  assert.equal((await freshDirections.read(dirOpId)).state, 'not_committed')
  assert.deepEqual(await readStoppedParticipantRecovery(request), applied)
  assert.deepEqual(await applyStoppedParticipantRecovery(request), applied)

  const retained = (await store.readStoppedRecoveryState()).state.executions
  const results = new ParticipantResultCustody(path.join(runtime, 'participant-results'))
  const operations = new ParticipantOperationCustody(path.join(runtime, 'participant-operations'), results)
  for (const ex of [runningEx, completedEx]) {
    const saved = retained[ex.executionId]!
    assert.equal(saved.closedNativeCustodies[ex.nativeCustodyId!]!.finalCommandSequence, null)
    await validateParticipantRecoveryReferences(saved, operations, results)
  }
})

test('latestLostSessionCustody selects unique latest lostSession and priorCalculationReports distinguishes direct fallback', () => {
  const mkClosed = (custodyId: string, closedAt: string, lost: boolean): ParticipantClosedNativeCustody => ({
    executionId: 'ex-1', nativeThreadId: 'thread-1', custodyId, closedAt,
    finalCommandSequence: lost ? null : 1, commands: [],
    ...(lost ? { lostSession: { basis: 'physical_process_exit' as const, evidenceSha256: hash(custodyId) } } : {}),
  })
  const base = execution('/tmp/rh-sel-test', 'ex-1', 'thread-1', 'live')

  // 0 lost custodies -> ambiguous.
  base.closedNativeCustodies = { c0: mkClosed('c0', '2026-11-26T10:00:00.000Z', false) }
  assert.throws(() => latestLostSessionCustody(base), /held_restart_predecessor_ambiguous/)

  // 1 lost custody -> selected.
  const c1 = mkClosed('c1', '2026-11-26T12:00:00.000Z', true)
  base.closedNativeCustodies = { c0: mkClosed('c0', '2026-11-26T10:00:00.000Z', false), c1 }
  assert.deepEqual(latestLostSessionCustody(base), c1)

  // Multiple lost custodies including earlier tie -> unique latest selected.
  const c1b = mkClosed('c1b', '2026-11-26T12:00:00.000Z', true)
  const c2 = mkClosed('c2', '2026-12-02T14:31:56.000Z', true)
  base.closedNativeCustodies = { c1, c1b, c2, c0: mkClosed('c0', '2026-12-03T00:00:00.000Z', false) }
  assert.deepEqual(latestLostSessionCustody(base), c2)

  // Tie for max timestamp -> ambiguous.
  const c2Tie = mkClosed('c2-tie', '2026-12-02T14:31:56.000Z', true)
  base.closedNativeCustodies = { c1, c2, c2Tie }
  assert.throws(() => latestLostSessionCustody(base), /held_restart_predecessor_ambiguous/)

  // Invalid / NaN closedAt on any lost custody -> ambiguous.
  const cBad = mkClosed('c-bad', 'not-a-timestamp', true)
  base.closedNativeCustodies = { cBad, c2 }
  assert.throws(() => latestLostSessionCustody(base), /held_restart_predecessor_ambiguous/)
  base.closedNativeCustodies = { cEmpty: mkClosed('c-empty', '', true) }
  assert.throws(() => latestLostSessionCustody(base), /held_restart_predecessor_ambiguous/)

  // priorCalculationReports returns null when lastNativeState or calculations.calculations is absent.
  assert.equal(priorCalculationReports({ lastNativeState: null }), null)
  assert.equal(priorCalculationReports({}), null)
  assert.equal(priorCalculationReports({ lastNativeState: { threadId: 'thread-1', control: {} } }), null)
  assert.equal(priorCalculationReports({ lastNativeState: { calculations: { status: 'ready' } } }), null)
  assert.deepEqual(priorCalculationReports({ lastNativeState: { calculations: { calculations: [{ calculation_id: 'a' }] } } }),
    [{ calculation_id: 'a' }])
})

function canonicalCalcJson(value: unknown): string {
  if (Array.isArray(value)) return '[' + value.map(canonicalCalcJson).join(',') + ']'
  if (value && typeof value === 'object') {
    const entries = Object.entries(value as Record<string, unknown>)
      .filter(([, v]) => v !== undefined)
      .sort(([a], [b]) => a.localeCompare(b))
    return '{' + entries.map(([k, v]) => JSON.stringify(k) + ':' + canonicalCalcJson(v)).join(',') + '}'
  }
  return JSON.stringify(value)
}

async function writeSealedCalcRecord(calcDir: string, record: CalculationRecord): Promise<string> {
  const dir = path.join(calcDir, hash(JSON.stringify(record.registeredBy.executionId)))
  await fs.promises.mkdir(dir, { recursive: true, mode: 0o700 })
  const raw = canonicalCalcJson(record) + '\n'
  await fs.promises.writeFile(path.join(dir, hash(JSON.stringify(record.plan.calculationId)) + '.json'), raw, { mode: 0o600 })
  return hash(raw)
}

function makeCalcPlan(workspace: string, calculationId: string): CalculationPlan {
  const runToken = 'run-token-' + calculationId + '-0001'
  return {
    calculationId, runToken, purpose: 'Fixture scientific calculation',
    command: 'node calc.cjs ' + runToken, cwd: workspace,
    source: { reference: path.join(workspace, 'calc.cjs'), identity: 'src-' + calculationId },
    parameters: { id: calculationId }, inputs: [],
    progress: { reference: path.join(workspace, calculationId + '.progress'), identity: runToken },
    stop: { action: 'interrupt' },
    qualification: {
      sourceIdentity: 'src-' + calculationId, evidence: [{ reference: 'fixture', identity: 'fixture' }],
      stoppingMechanism: 'interrupt', resumptionMechanism: 'receipt', repeatedWorkBound: '1 batch', compatibility: 'same',
    },
    stateReceiptPath: path.join(workspace, calculationId + '.receipt.json'),
    resume: { owner: 'researcher', instructions: 'resume', needed: [] },
    quotaPolicy: 'finish_local',
  }
}

async function makeCommandScopeFixture(input: {
  liveMachine: string; liveBootUuid: string; cgroupDevice: number; cgroupInode: number
  inv: string; mainPid: number; processes: JsonObject[]; beforeAt: string; afterAt: string
}) {
  const unitName = 'vector-mosaic-rh-mission.service', cgroupPath = '/system.slice/' + unitName
  const rootPerm = { directory: { uid: 0, gid: 0, mode: 0o555 }, procs: { uid: 0, gid: 0, mode: 0o644 }, threads: { uid: 0, gid: 0, mode: 0o644 } }
  const physHost = { boot_id: input.liveBootUuid, machine_id_sha256: hash(input.liveMachine), nodename: 'staging.example.invalid' }
  const before: JsonObject = {
    observed_at: input.beforeAt, physical_host: physHost,
    unit: { Id: unitName, ControlGroup: cgroupPath, InvocationID: input.inv, ActiveState: 'active', MainPID: String(input.mainPid) },
    processes: input.processes,
  }
  const after: JsonObject = {
    observed_at: input.afterAt, physical_host: physHost, original_invocation_id: input.inv,
    original_control_group: cgroupPath, original_identities_checked: input.processes.length,
    unit: { Id: unitName, ControlGroup: '', InvocationID: '', ActiveState: 'inactive', MainPID: '0' },
    processes: [],
  }
  const scope: JsonObject = {
    schema: 'workstation_control.command_scope_closure.v1',
    before: {
      phase: 'before', machine_id: input.liveMachine, boot_id: input.liveBootUuid, monotonic_usec: 10_000_000,
      observed_at: input.beforeAt, principal_uid: 999, cgroup_path: cgroupPath,
      migration_permissions: [{ path: '/', ...rootPerm }, { path: '/system.slice', ...rootPerm }, { path: cgroupPath, ...rootPerm }],
      unit: { Id: unitName, ControlGroup: cgroupPath, InvocationID: input.inv, ActiveState: 'active',
        MainPID: String(input.mainPid), ExecMainPID: String(input.mainPid), Delegate: 'no', User: 'research-user' },
      hierarchy: { device: input.cgroupDevice, inode: input.cgroupInode, populated: 1, nodes: [{
        path: cgroupPath, pids: input.processes.map(p => Number(p.pid)),
        members: input.processes.map(p => ({ pid: Number(p.pid), start_ticks: Number(p.start_ticks), uid: [999, 999, 999, 999],
          effective_caps: '0'.repeat(16), permitted_caps: '0'.repeat(16), ambient_caps: '0'.repeat(16), cgroup: cgroupPath })),
      }] },
    },
    after: {
      phase: 'after', machine_id: input.liveMachine, boot_id: input.liveBootUuid, monotonic_usec: 20_000_000,
      observed_at: input.afterAt, principal_uid: 999, cgroup_path: cgroupPath,
      migration_permissions: [{ path: '/', ...rootPerm }, { path: '/system.slice', ...rootPerm }],
      unit: { Id: unitName, ControlGroup: '', InvocationID: '', ActiveState: 'inactive',
        MainPID: '0', Delegate: 'no', User: 'research-user' },
      hierarchy: null,
    },
  }
  return { before, after, scope }
}

async function readLiveCgroupIdentity() {
  const liveBootUuid = (await fs.promises.readFile('/proc/sys/kernel/random/boot_id', 'utf8')).trim()
  const liveBoot = liveBootUuid.replaceAll('-', '')
  const liveMachine = (await fs.promises.readFile('/etc/machine-id', 'utf8')).trim()
  let cgroupDevice = 29, cgroupInode = 999
  try {
    const st = await fs.promises.stat('/sys/fs/cgroup/system.slice/vector-mosaic-rh-mission.service')
    cgroupDevice = st.dev; cgroupInode = st.ino
  } catch (err) {
    if ((err as NodeJS.ErrnoException).code !== 'ENOENT') throw err
  }
  return { liveBootUuid, liveBoot, liveMachine, cgroupDevice, cgroupInode }
}

function makeCrashScopeSource(input: {
  liveMachine: string; liveBootUuid: string; liveBoot: string; cgroupDevice: number; cgroupInode: number
  donorRelease: string; originalInv: string; maintInv: string; observedAt: string; afterAt: string
}): JsonObject {
  const unitName = 'vector-mosaic-rh-mission.service', cgroupPath = '/system.slice/' + unitName
  const originalBoot = input.liveBoot.startsWith('a') ? 'b' + input.liveBoot.slice(1) : 'a' + input.liveBoot.slice(1)
  const rootPerm = { directory: { uid: 0, gid: 0, mode: 0o555 }, procs: { uid: 0, gid: 0, mode: 0o644 }, threads: { uid: 0, gid: 0, mode: 0o644 } }
  const ev = (boot: string, inv: string, msg: string, mono: number, rt: number, extra: JsonObject = {}): JsonObject => ({
    _BOOT_ID: boot, _MACHINE_ID: input.liveMachine, _PID: '1', UNIT: unitName, INVOCATION_ID: inv, MESSAGE_ID: msg,
    __MONOTONIC_TIMESTAMP: String(mono), __REALTIME_TIMESTAMP: String(rt), ...extra,
  })
  return {
    schema: 'workstation_control.rh_stopped_crash_scope.v1', unit: unitName,
    original_invocation: input.originalInv, original_boot_id: originalBoot, original_release_sha: input.donorRelease,
    original_events: [
      ev(originalBoot, input.originalInv, '7d4958e842da4a758f6c1cdc7b36dcc5', 1_000_000, 1_796_210_000_000_000, { JOB_TYPE: 'start' }),
      ev(originalBoot, input.originalInv, '39f53479d3a045ac8e11786248231fbf', 1_500_000, 1_796_210_000_500_000, { JOB_TYPE: 'start', JOB_RESULT: 'done' }),
    ],
    maintenance_before: {
      phase: 'before', machine_id: input.liveMachine, boot_id: input.liveBootUuid, monotonic_usec: 20_000_000, observed_at: input.observedAt,
      principal_uid: 999, cgroup_path: cgroupPath,
      migration_permissions: [{ path: '/', ...rootPerm }, { path: '/system.slice', ...rootPerm }, { path: cgroupPath, ...rootPerm }],
      unit: { Id: unitName, MainPID: '4200', ExecMainPID: '4200', ExecMainStartTimestampMonotonic: '11500000',
        ActiveState: 'deactivating', InvocationID: input.maintInv, ControlGroup: cgroupPath, Delegate: 'no', User: 'research-user', KillMode: 'control-group' },
      hierarchy: { device: input.cgroupDevice, inode: input.cgroupInode, populated: 1, nodes: [{ path: cgroupPath, pids: [4200],
        members: [{ pid: 4200, start_ticks: 1150, uid: [999, 999, 999, 999], effective_caps: '0'.repeat(16), permitted_caps: '0'.repeat(16), ambient_caps: '0'.repeat(16), cgroup: cgroupPath }] }] },
    },
    maintenance_after: {
      phase: 'after', machine_id: input.liveMachine, boot_id: input.liveBootUuid, monotonic_usec: 30_000_000, observed_at: input.afterAt,
      principal_uid: 999, cgroup_path: cgroupPath,
      migration_permissions: [{ path: '/', ...rootPerm }, { path: '/system.slice', ...rootPerm }],
      unit: { Id: unitName, MainPID: '0', ExecMainPID: '4200', ExecMainStartTimestampMonotonic: '11500000',
        ActiveState: 'failed', InvocationID: input.maintInv, ControlGroup: '', Delegate: 'no', User: 'research-user', KillMode: 'control-group' },
      hierarchy: null,
    },
    clock_ticks_per_second: 100, machine_id: input.liveMachine, boot_id: input.liveBoot,
    journal_invocations: [input.maintInv, input.originalInv],
    manager_events: [
      ev(input.liveBoot, input.maintInv, '7d4958e842da4a758f6c1cdc7b36dcc5', 10_000_000, 1_796_220_000_000_000, { JOB_TYPE: 'start' }),
      ev(input.liveBoot, input.maintInv, '39f53479d3a045ac8e11786248231fbf', 12_000_000, 1_796_220_002_000_000, { JOB_TYPE: 'start', JOB_RESULT: 'done' }),
      ev(input.liveBoot, input.maintInv, 'de5b426a63be47a7b6ac3eaac82e2f6f', 18_000_000, 1_796_220_008_000_000, { JOB_TYPE: 'stop' }),
      ev(input.liveBoot, input.maintInv, '98e322203f7a4ed290d09fe03c09fe15', 22_000_000, 1_796_220_012_000_000, { COMMAND: 'ExecStart', EXIT_CODE: 'killed', EXIT_STATUS: '9' }),
      ev(input.liveBoot, input.maintInv, 'd9b373ed55a64feb8242e02dbe79a49c', 23_000_000, 1_796_220_013_000_000, { UNIT_RESULT: 'signal' }),
      ev(input.liveBoot, input.maintInv, '9d1aaa27d60140bd96365438aad20286', 24_000_000, 1_796_220_014_000_000, { JOB_TYPE: 'stop', JOB_RESULT: 'done' }),
    ],
    journal_observed_monotonic_usec: 31_000_000,
  }
}

test('held_restart supports multiple lostSession custodies, earlier-crash receipts, and unverified not_launched_before_crash through replay', rootLane, async t => {
  const root = await fs.promises.mkdtemp(path.join(os.tmpdir(), 'rh-held-restart-multi-'))
  t.after(() => fs.promises.rm(root, { recursive: true, force: true }))
  const runtime = path.join(root, 'runtime')
  const donorRelease = '0000000000000000000000000000000000000000'
  const donorRoot = path.join(root, 'releases', donorRelease)
  const boundaryFile = path.join(donorRoot, 'systems/workstation_control/packages/codex-thread-core/dist/boundary.js')
  const hostFile = path.join(donorRoot, 'systems/workstation_control/services/rh-mission-host/dist/participant-host.js')
  await fs.promises.mkdir(path.dirname(boundaryFile), { recursive: true, mode: 0o755 })
  await fs.promises.mkdir(path.dirname(hostFile), { recursive: true, mode: 0o755 })
  await fs.promises.writeFile(boundaryFile, "throw new Error('complete historical custody requires the immediately preceding closed Session and its actual final cut')\n", { mode: 0o644 })
  await fs.promises.writeFile(hostFile, "this.boundaries.get(executionId)?.restoreClosedManagedCustody(threadId, Object.values(execution.closedNativeCustodies), null)\nconst content = await callbacks.onManagedParticipantIdentityMaterialized(identity)\n", { mode: 0o644 })

  const live = await readLiveCgroupIdentity()
  const bound = { mission_id: 'mission.example.bsd.fixture1', workspace_root: path.join(root, 'workspace'), release_sha: donorRelease }
  const execId = randomUUID(), threadId = randomUUID()
  const custody1 = 'custody-crash-1', custody2 = 'custody-crash-2', custody3 = 'custody-held-3'
  const ex = execution(root, execId, threadId, custody1)
  ex.nativeHelpers = {}
  const instrOwner = path.join(donorRoot, 'docs', 'systems', 'mathematical_research', 'Instructions')
  await fs.promises.mkdir(instrOwner, { recursive: true })
  for (const name of ['AGENTS.md', 'Researcher.md']) {
    await fs.promises.writeFile(path.join(instrOwner, name), 'Canonical fixture source: ' + name)
  }
  const instructions = resolveParticipantInstructions(donorRoot, ex.role)
  ex.request = { ...ex.request, instructionHierarchy: instructions.instructionHierarchy,
    developerInstructions: [...instructions.roleInstructions, ex.request.developerInstructions].join('\n') }
  await fs.promises.mkdir(ex.workspaceRoot, { recursive: true, mode: 0o755 })
  await fs.promises.mkdir(path.join(runtime, 'participant-communications'), { recursive: true, mode: 0o700 })
  await new ParticipantDirectionCustody(path.join(runtime, 'participant-directions'), bound.mission_id).pending()

  const controlDir = path.join(runtime, 'participant-control')
  const forbidden = async (): Promise<never> => { throw new Error('staging recovery cannot run a worker') }
  const control = new ParticipantControl({ directory: controlDir, binding: bound, accountBinding: 'fixture', owners: {
    stop: async () => ({ state: 'pending', result: { participant_quiescence: null } }), prepareResume: forbidden, prepareRecoverySource: forbidden,
    reconcileOperation: forbidden, readCapacity: forbidden, readAllowance: forbidden } })
  t.after(() => control.close())
  await control.execute({ operation: 'pause', operation_id: pauseId, binding: bound, input: { reason: 'operator', detail: 'Operator hold' } })
  const pause = await readStoppedParticipantControl(controlDir, bound, pauseId)
  const calcDir = path.join(runtime, 'participant-calculations')

  // Write calculations:
  // 1) calc-earlier-lost: registered in crash 1 (custody1), completed_by_receipt in crash 1.
  const earlierPlan = makeCalcPlan(ex.workspaceRoot, 'calc-earlier-lost')
  const earlierRecord: CalculationRecord = {
    schemaVersion: 'workstation_control.rh_calculation_custody.v1', missionId: bound.mission_id,
    registrationOperationId: 'reg-earlier', registeredBy: binding(ex), workspaceRoot: ex.workspaceRoot,
    plan: earlierPlan, launchScope: { custodyId: custody1, afterCommandSequence: 0 }, scopeTransitions: [],
    target: null, createdAt: '2026-12-01T13:00:00.000Z',
    admission: { state: 'supported', planDigest: calculationPlanDigest(earlierPlan), evidence: { owner: 'fixture' } },
    stop: null, observation: null, retainedTerminal: null,
  }
  const earlierRegSha = await writeSealedCalcRecord(calcDir, earlierRecord)
  const earlierCheck: JsonObject = {
    calculation_id: earlierPlan.calculationId, execution_id: ex.executionId, participant_id: ex.participantId,
    native_thread_id: threadId, workspace_root: ex.workspaceRoot,
    registration_operation_id: earlierRecord.registrationOperationId, registered_at: earlierRecord.createdAt,
    source_identity: earlierPlan.source.identity, source_reference: earlierPlan.source.reference,
    receipt_path: earlierPlan.stateReceiptPath, plan_sha256: earlierRecord.admission.planDigest,
    launch_scope: earlierRecord.launchScope, registration_sha256: earlierRegSha, registration: { sha256: earlierRegSha },
    original_managed_terminal: null, original_native_target: null, original_native_observation: null,
    outcome: 'completed_by_receipt',
    files: [{ path: path.join(ex.workspaceRoot, 'earlier.out'), bytes: 42, sha256: hash('earlier-out') }],
    receipt: { path: earlierPlan.stateReceiptPath, bytes: 88, sha256: hash('earlier-receipt') },
    receipt_sha256: hash('earlier-receipt'), receipt_exit_code: 0, completed_units: 4, total_units: 4,
  }

  // 2) calc-stopped: retainedTerminal stopped calculation.
  const stoppedPlan = makeCalcPlan(ex.workspaceRoot, 'calc-stopped')
  const stoppedTarget = { ...binding(ex), turnId: 'turn-s', itemId: 'item-s', processId: '41001' }
  const stoppedFiles = [{ path: path.join(ex.workspaceRoot, 'stopped.out'), size: 12, identity: hash('stopped-out') }]
  const stoppedFilePins = stoppedFiles.map(f => ({ ...f, dev: 1, ino: 1001, mtimeMs: 1700000000000, ctimeMs: 1700000000000 }))
  const stoppedReceipt = {
    schemaVersion: 'workstation_control.rh_calculation_state.v1' as const,
    calculationId: stoppedPlan.calculationId, runToken: stoppedPlan.runToken,
    sourceIdentity: stoppedPlan.source.identity, parameters: stoppedPlan.parameters, inputs: [],
    revision: 1, disposition: 'completed' as const, exitCode: 0, progress: { done: 1 },
    files: stoppedFiles, continuation: null, resumedFrom: null, resumedMaterials: null,
  }
  const stoppedObs: CalculationRecord['observation'] = {
    state: 'stopped', reason: 'terminal_workload_state_verified', disposition: 'completed',
    target: stoppedTarget, receipt: stoppedReceipt, files: stoppedFilePins, nativeOutcome: null,
    settlement: { source: 'original_native_command_owner', descendantStatus: 'settled' },
  }
  const stoppedRecord: CalculationRecord = {
    schemaVersion: 'workstation_control.rh_calculation_custody.v1', missionId: bound.mission_id,
    registrationOperationId: 'reg-stopped', registeredBy: binding(ex), workspaceRoot: ex.workspaceRoot,
    plan: stoppedPlan, launchScope: { custodyId: custody1, afterCommandSequence: 0 }, scopeTransitions: [],
    target: stoppedTarget, createdAt: '2026-12-01T13:05:00.000Z',
    admission: { state: 'supported', planDigest: calculationPlanDigest(stoppedPlan), evidence: { owner: 'fixture' } },
    stop: null, observation: stoppedObs, retainedTerminal: { receipt: stoppedReceipt, files: stoppedFilePins },
  }
  await writeSealedCalcRecord(calcDir, stoppedRecord)

  // 3) calc-unverified-not-launched: registered in crash 2 (custody2) with admission.state === 'unverified'.
  const unlaunchedPlan = makeCalcPlan(ex.workspaceRoot, 'calc-unverified-not-launched')
  const unlaunchedObs: CalculationRecord['observation'] = {
    state: 'not_launched', reason: 'complete_held_interval_without_launch', disposition: 'unresolved',
    target: null, receipt: null, files: [], settlement: null, nativeOutcome: null,
  }
  const unlaunchedRecord: CalculationRecord = {
    schemaVersion: 'workstation_control.rh_calculation_custody.v1', missionId: bound.mission_id,
    registrationOperationId: 'reg-unverified', registeredBy: binding(ex), workspaceRoot: ex.workspaceRoot,
    plan: unlaunchedPlan, launchScope: { custodyId: custody2, afterCommandSequence: 0 }, scopeTransitions: [],
    target: null, createdAt: '2026-12-02T14:00:00.000Z',
    admission: { state: 'unverified', planDigest: calculationPlanDigest(unlaunchedPlan), evidence: { reason: 'actual_demonstration_original_unavailable' } },
    stop: null, observation: unlaunchedObs, retainedTerminal: null,
  }
  const unlaunchedRegSha = await writeSealedCalcRecord(calcDir, unlaunchedRecord)
  const unlaunchedCheck: JsonObject = {
    calculation_id: unlaunchedPlan.calculationId, execution_id: ex.executionId, participant_id: ex.participantId,
    native_thread_id: threadId, workspace_root: ex.workspaceRoot,
    registration_operation_id: unlaunchedRecord.registrationOperationId, registered_at: unlaunchedRecord.createdAt,
    source_identity: unlaunchedPlan.source.identity, source_reference: unlaunchedPlan.source.reference,
    receipt_path: unlaunchedPlan.stateReceiptPath, plan_sha256: unlaunchedRecord.admission.planDigest,
    launch_scope: unlaunchedRecord.launchScope, registration_sha256: unlaunchedRegSha, registration: { sha256: unlaunchedRegSha },
    original_managed_terminal: null, original_native_target: null,
    original_native_observation: unlaunchedObs as unknown as JsonObject,
    outcome: 'not_launched_before_crash', receipt_absent: true, receipt_sha256: null,
  }

  // 4) calc-completed-oversized-before-crash: registered in crash 2 (custody2), exited 0 with >64 KiB receipt rejected before crash.
  const oversizedPlan = makeCalcPlan(ex.workspaceRoot, 'calc-completed-oversized-before-crash')
  const oversizedTarget = { ...binding(ex), turnId: 'turn-ov', itemId: 'item-ov', processId: '41099' }
  const oversizedOutPath = path.join(ex.workspaceRoot, 'oversized-out.json')
  const oversizedPayload = '{"done":true}\n'
  await fs.promises.writeFile(oversizedOutPath, oversizedPayload, { mode: 0o600 })
  const oversizedPayloadSha = hash(oversizedPayload)
  const oversizedReceiptFiles = [{ path: oversizedOutPath, size: Buffer.byteLength(oversizedPayload), identity: 'sha256:' + oversizedPayloadSha }]
  const oversizedReceiptBody = {
    schemaVersion: 'workstation_control.rh_calculation_state.v1',
    calculationId: oversizedPlan.calculationId, runToken: oversizedPlan.runToken,
    sourceIdentity: oversizedPlan.source.identity, parameters: oversizedPlan.parameters, inputs: oversizedPlan.inputs,
    revision: 1, disposition: 'completed', exitCode: 0,
    progress: { completed: 316, total: 316, padding: 'p'.repeat(70 * 1024) },
    files: oversizedReceiptFiles, continuation: null, resumedFrom: null, resumedMaterials: null,
  }
  const oversizedReceiptBytes = Buffer.from(JSON.stringify(oversizedReceiptBody), 'utf8')
  assert.ok(oversizedReceiptBytes.length > 64 * 1024)
  await fs.promises.writeFile(oversizedPlan.stateReceiptPath, oversizedReceiptBytes, { mode: 0o600 })
  const oversizedReceiptSha = createHash('sha256').update(oversizedReceiptBytes).digest('hex')
  const oversizedObs: CalculationRecord['observation'] = {
    state: 'pending', reason: 'calculation_metadata_file_invalid', disposition: 'unresolved',
    target: oversizedTarget, receipt: null, files: [],
    settlement: { source: 'original_native_command_owner', descendantStatus: 'settled' },
    nativeOutcome: {
      executionId: ex.executionId, custodyId: custody2, operationId: 'poll-ov', state: 'completed', reason: null,
      result: { itemId: oversizedTarget.itemId, turnId: oversizedTarget.turnId, processId: oversizedTarget.processId,
        totalOutputBytes: 0, omittedOutputBytes: 0, outputScope: 'retained_head_tail_snapshot',
        outputOwner: 'original_native_operation', exited: true, exitCode: 0, controlApplied: false,
        descendantStatus: 'settled', error: null, snapshotMode: 'current', sourceCommandMatches: true },
    },
  }
  const oversizedRecord: CalculationRecord = {
    schemaVersion: 'workstation_control.rh_calculation_custody.v1', missionId: bound.mission_id,
    registrationOperationId: 'reg-oversized', registeredBy: binding(ex), workspaceRoot: ex.workspaceRoot,
    plan: oversizedPlan, launchScope: { custodyId: custody2, afterCommandSequence: 1 }, scopeTransitions: [],
    target: oversizedTarget, createdAt: '2026-12-02T14:05:00.000Z',
    admission: { state: 'supported', planDigest: calculationPlanDigest(oversizedPlan), evidence: { owner: 'fixture' } },
    stop: null, observation: oversizedObs, retainedTerminal: null,
  }
  const oversizedRegSha = await writeSealedCalcRecord(calcDir, oversizedRecord)
  const oversizedCheck: JsonObject = {
    calculation_id: oversizedPlan.calculationId, execution_id: ex.executionId, participant_id: ex.participantId,
    native_thread_id: threadId, workspace_root: ex.workspaceRoot,
    registration_operation_id: oversizedRecord.registrationOperationId, registered_at: oversizedRecord.createdAt,
    source_identity: oversizedPlan.source.identity, source_reference: oversizedPlan.source.reference,
    receipt_path: oversizedPlan.stateReceiptPath, plan_sha256: oversizedRecord.admission.planDigest,
    launch_scope: oversizedRecord.launchScope, registration_sha256: oversizedRegSha, registration: { sha256: oversizedRegSha },
    original_managed_terminal: null, original_native_target: oversizedTarget as unknown as JsonObject,
    original_native_observation: oversizedObs as unknown as JsonObject,
    outcome: 'completed_by_verified_receipt_before_crash',
    receipt: { path: oversizedPlan.stateReceiptPath, bytes: oversizedReceiptBytes.length, sha256: oversizedReceiptSha },
    receipt_sha256: oversizedReceiptSha, receipt_exit_code: 0,
    completed_units: 316, total_units: 316,
    files: [{ path: oversizedOutPath, bytes: Buffer.byteLength(oversizedPayload), sha256: oversizedPayloadSha }],
  }

  // Helper to build a crashed_service retained_execution lastNativeState.
  const crashLastState = (observedAt: string, calcReports: JsonObject[]): JsonObject => ({
    state: 'retained_execution', pause_operation_id: pauseId,
    participant: {
      executionId: ex.executionId, threadId, mode: 'goal', freshness: 'fresh', lifecycle: 'parking', observedAt,
      threadStatus: { type: 'idle' }, latestTurn: { id: randomUUID(), status: 'completed' }, activeTurnId: null,
      pendingOwnerOperations: 0, uncertainInputs: [], readErrors: [], commands: [], commandCoverage: 'recovered_partial',
      internalHelpers: [], goalStatus: 'paused',
      control: { executionId: ex.executionId, custodyId: randomUUID(), helpersCoverage: 'current_family_incarnation', helperMembers: [], helperGeneration: 0,
        held: true, admittedToolCalls: [], unresolvedCodeModeExecutions: [], admittedTools: 0, activeInference: 0, activeOwnerOperations: 0,
        waitingInference: 0, blockedTools: 0, familyAdmittedTools: 0, familyActiveInference: 0, familyActiveOwnerOperations: 0, familyWaitingInference: 0, commandSequence: 0 },
    },
    calculations: { status: 'pending', command_coverage: 'recovered_partial', observed_at: observedAt,
      unregistered_pending_commands: [], unresolved_native_helpers: [], calculations: calcReports },
    nativeOutputs: { status: 'pending', execution_id: ex.executionId, receipts: [], pending: [{ reason: 'native_execution_read_not_current' }] },
  })
  const pendingCalcReport = (calculationId: string): JsonObject => ({
    calculation_id: calculationId, state: 'pending', reason: 'original_command_coverage_incomplete', disposition: 'unresolved',
    target: null, nativeOutcome: null, settlement: null, receipt: null, files: [],
  })

  // Apply Crash 1 (2026-12-01T14:00:10Z) covering calc-earlier-lost + calc-stopped.
  const reloadStore = async () => {
    const s = new ParticipantStateStore(path.join(runtime, 'participants.json'), bound.mission_id)
    await s.load()
    return s
  }
  const store = await reloadStore()
  ex.failure = { outcome: 'unresolved', execution_id: ex.executionId, phase: 'running', site: 'recover_native_participant', error_class: 'Error',
    source_locations: [{ module: 'codex-thread-core/boundary', line: 1, column: 1 }, { module: 'participant-host', line: 1, column: 1 }, { module: 'participant-host', line: 2, column: 1 }] }
  ex.lastNativeState = crashLastState('2026-12-01T14:00:00.000Z', [
    { calculation_id: stoppedPlan.calculationId, ...stoppedObs },
    pendingCalcReport(earlierPlan.calculationId),
  ])
  await store.update(state => { state.executions = { [ex.executionId]: ex } })

  const crash1Init = await store.readStoppedRecoveryState()
  const crash1MaintInv = '11111111111111111111111111111111'
  const crash1Manifest = await writeCrashMaintenanceFixture(runtime, bound, { boot_id: live.liveBootUuid, maintenance_invocation: crash1MaintInv },
    [{ epoch_id: ex.executionId, thread_id: threadId }])
  const crash1Res = await applyStoppedParticipantRecovery({
    schema_version: 'workstation_control.rh_stopped_participant_recovery_request.v1', ...bound,
    runtime_dir: runtime, operation_id: randomUUID(), participant_index_sha256: crash1Init.participantIndexSha256,
    anchor_execution_id: ex.executionId,
    original_pause: { operation_id: pauseId, revision: pause.state.revision, state_sha256: pause.stateSha256, operation_sha256: pause.operationSha256 },
    crashed_service: {
      ...crash1Manifest, source_release_root: donorRoot,
      physical_scope: await seal(root, 'crash1-scope.json', makeCrashScopeSource({
        ...live, donorRelease, originalInv: 'aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa', maintInv: crash1MaintInv,
        observedAt: '2026-12-01T14:00:00.000Z', afterAt: '2026-12-01T14:00:10.000Z',
      })),
      calculation_custody: await seal(root, 'crash1-calcs.json', {
        schema_version: 'workstation_control.rh_stopped_calculation_evidence.v1', mission_id: bound.mission_id, release_sha: bound.release_sha,
        checks: [earlierCheck],
      }),
    },
    input_reconciliations: [], collection_reconciliations: [],
  })
  assert.equal(crash1Res.status, 'completed')

  // Advance execution to custody2 and apply Crash 2 (2026-12-02T14:15:10Z) covering calc-stopped, calc-earlier-lost (pending, from crash1!), and calc-unverified-not-launched (from crash2!).
  const store2 = await reloadStore()
  await store2.update(state => {
    const cur = state.executions[ex.executionId]!
    cur.nativeCustodyId = custody2
    cur.phase = 'suspending'
    cur.lastNativeState = crashLastState('2026-12-02T14:15:00.000Z', [
      { calculation_id: stoppedPlan.calculationId, ...stoppedObs },
      pendingCalcReport(earlierPlan.calculationId),
      pendingCalcReport(unlaunchedPlan.calculationId),
      { ...pendingCalcReport(oversizedPlan.calculationId), target: oversizedTarget },
    ])
  })
  const crash2Init = await store2.readStoppedRecoveryState()
  const crash2MaintInv = '22222222222222222222222222222222'
  const crash2Manifest = await writeCrashMaintenanceFixture(runtime, bound, { boot_id: live.liveBootUuid, maintenance_invocation: crash2MaintInv },
    [{ epoch_id: ex.executionId, thread_id: threadId }])
  const crash2Res = await applyStoppedParticipantRecovery({
    schema_version: 'workstation_control.rh_stopped_participant_recovery_request.v1', ...bound,
    runtime_dir: runtime, operation_id: randomUUID(), participant_index_sha256: crash2Init.participantIndexSha256,
    anchor_execution_id: ex.executionId,
    original_pause: { operation_id: pauseId, revision: pause.state.revision, state_sha256: pause.stateSha256, operation_sha256: pause.operationSha256 },
    crashed_service: {
      ...crash2Manifest, source_release_root: donorRoot,
      physical_scope: await seal(root, 'crash2-scope.json', makeCrashScopeSource({
        ...live, donorRelease, originalInv: 'bbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbb', maintInv: crash2MaintInv,
        observedAt: '2026-12-02T14:15:00.000Z', afterAt: '2026-12-02T14:15:10.000Z',
      })),
      calculation_custody: await seal(root, 'crash2-calcs.json', {
        schema_version: 'workstation_control.rh_stopped_calculation_evidence.v1', mission_id: bound.mission_id, release_sha: bound.release_sha,
        checks: [earlierCheck, unlaunchedCheck, oversizedCheck],
      }),
    },
    input_reconciliations: [], collection_reconciliations: [],
  })
  assert.equal(crash2Res.status, 'completed')

  // Now advance execution to custody3 (held zero-command restart on 00000000) with BOTH lostSession custodies present!
  const rolloutPath = path.join(root, `rollout-2026-12-02T14-35-00-${threadId}.jsonl`)
  await fs.promises.writeFile(rolloutPath, JSON.stringify({ type: 'session_meta', payload: { id: threadId } }) + '\n', { mode: 0o644 })
  const rolloutStat = await fs.promises.stat(rolloutPath)
  const heldObservedAt = '2026-12-02T14:38:00.000Z', heldBeforeAt = '2026-12-02T14:39:00.000Z', heldAfterAt = '2026-12-02T14:40:00.000Z'
  const store3 = await reloadStore()
  await store3.update(state => {
    const cur = state.executions[ex.executionId]!
    cur.nativeCustodyId = custody3
    cur.phase = 'suspended'
    cur.failure = null
    cur.lastNativeState = {
      state: 'parked', pause_operation_id: pauseId,
      participant: {
        executionId: ex.executionId, threadId, mode: 'goal', freshness: 'fresh', lifecycle: 'suspended', observedAt: heldObservedAt,
        threadStatus: { type: 'idle' }, latestTurn: { id: randomUUID(), status: 'completed' }, activeTurnId: null,
        pendingOwnerOperations: 0, uncertainInputs: [], readErrors: [], commands: [], commandCoverage: 'connection_lifetime',
        internalHelpers: [], goalStatus: 'paused',
        control: { executionId: ex.executionId, custodyId: custody3, helpersCoverage: 'current_family_incarnation', helperMembers: [], helperGeneration: 0,
          held: true, admittedToolCalls: [], unresolvedCodeModeExecutions: [], admittedTools: 0, activeInference: 0, activeOwnerOperations: 0,
          waitingInference: 0, blockedTools: 0, familyAdmittedTools: 0, familyActiveInference: 0, familyActiveOwnerOperations: 0, familyWaitingInference: 0, commandSequence: 0 },
      },
    }
  })

  const heldInit = await store3.readStoppedRecoveryState()
  const mainPid = 5100
  const heldProcesses: JsonObject[] = [
    { pid: mainPid, ppid: 1, uid: 999, exe: '/usr/bin/node', cwd: donorRoot, start_ticks: 1000, canonical_fds: [] },
    { pid: mainPid + 1, ppid: mainPid, uid: 999, exe: '/usr/bin/python3', cwd: donorRoot, start_ticks: 1010, canonical_fds: [],
      bridge_binding: { script: path.join(donorRoot, 'scripts/tools/rh_mission.py'), operation: 'host-bridge-worker',
        parent_pid: mainPid, mission_id: bound.mission_id, workspace_root: bound.workspace_root, runtime_dir: runtime, project_id: 'bsd' } },
    { pid: mainPid + 2, ppid: mainPid, uid: 999, exe: path.join(donorRoot, RELEASE_CODEX_CLI_RELATIVE_PATH), cwd: runtime,
      start_ticks: 1020, start_unix_ms: Date.parse('2026-12-02T14:35:00.000Z'),
      permission_profile_id: missionPermissionProfileId(bound.mission_id, bound.release_sha), workspace_root: ex.workspaceRoot,
      canonical_fds: [{ fd: 3, path: rolloutPath, device: rolloutStat.dev, inode: rolloutStat.ino, bytes: rolloutStat.size }] },
  ]
  const heldScope = await makeCommandScopeFixture({
    ...live, inv: '33333333333333333333333333333333', mainPid, processes: heldProcesses, beforeAt: heldBeforeAt, afterAt: heldAfterAt,
  })
  const heldStatus: JsonObject = {
    result: {
      binding: bound, state: { pauses: pause.state.pauses, revision: pause.state.revision },
      host: { recovery: { status: 'ready' }, retained_readers: [],
        participants: { restriction_active: true, pending_direction_operations: [], executions: [{ executionId: ex.executionId }] } },
    },
  }
  const heldRequest = {
    schema_version: 'workstation_control.rh_stopped_participant_recovery_request.v1', ...bound,
    runtime_dir: runtime, operation_id: randomUUID(), participant_index_sha256: heldInit.participantIndexSha256,
    anchor_execution_id: ex.executionId,
    original_pause: { operation_id: pauseId, revision: pause.state.revision, state_sha256: pause.stateSha256, operation_sha256: pause.operationSha256 },
    held_restart: {
      hold_release_sha: bound.release_sha,
      status: await seal(root, 'held-status.json', heldStatus),
      processes_before: await seal(root, 'held-before.json', heldScope.before),
      processes_after: await seal(root, 'held-after.json', heldScope.after),
      service_scope: await seal(root, 'held-scope.json', heldScope.scope),
    },
    input_reconciliations: [], collection_reconciliations: [],
  }

  const inspected = await inspectStoppedParticipantRecovery(heldRequest)
  assert.equal(inspected.status, 'ready')
  const applied = await applyStoppedParticipantRecovery(heldRequest)
  assert.equal(applied.status, 'completed')
  assert.deepEqual(await readStoppedParticipantRecovery(heldRequest), applied)
  assert.deepEqual(await applyStoppedParticipantRecovery(heldRequest), applied)

  const retained = (await store.readStoppedRecoveryState()).state.executions[ex.executionId]!
  assert.equal(Object.values(retained.closedNativeCustodies).filter(c => c.lostSession).length, 2)
  const results = new ParticipantResultCustody(path.join(runtime, 'participant-results'))
  const operations = new ParticipantOperationCustody(path.join(runtime, 'participant-operations'), results)
  await validateParticipantRecoveryReferences(retained, operations, results)

  // Verify the archived work facts resolved calc-earlier-lost against crash1 and calc-unverified-not-launched against crash2!
  const heldRef = retained.closedNativeCustodyRecovery![custody3]!.recovery
  const crash1Ref = retained.closedNativeCustodyRecovery![custody1]!.recovery
  const crash2Ref = retained.closedNativeCustodyRecovery![custody2]!.recovery
  const heldEvidence = await results.readComplete(heldRef.evidence.handle, binding(retained), heldRef.evidence.payloadSha256)
  const work = asObject(asObject((heldEvidence.originals as JsonObject[])[0]!).work)
  assert.equal(work.calculation_inventory_mode, undefined)
  assert.deepEqual(work.prior, crash2Ref)
  const facts = work.calculations as JsonObject[]
  const earlierFact = facts.find(f => f.calculation_id === earlierPlan.calculationId)!
  const unlaunchedFact = facts.find(f => f.calculation_id === unlaunchedPlan.calculationId)!
  const oversizedFact = facts.find(f => f.calculation_id === oversizedPlan.calculationId)!
  assert.equal(earlierFact.basis, 'original_lost_session')
  assert.equal(asObject(asObject(asObject(earlierFact.result).settlement).workload).operationId, crash1Ref.operationId)
  assert.equal(unlaunchedFact.basis, 'original_lost_session')
  assert.equal(asObject(asObject(asObject(unlaunchedFact.result).settlement).workload).operationId, crash2Ref.operationId)
  assert.equal(asObject(asObject(asObject(unlaunchedFact.result).settlement).workload).outcome, 'not_launched_before_crash')
  assert.equal(oversizedFact.basis, 'original_lost_session')
  assert.equal(asObject(oversizedFact.result).state, 'physically_closed')
  assert.equal(asObject(oversizedFact.result).disposition, 'completed')
  assert.equal(asObject(asObject(asObject(oversizedFact.result).settlement).workload).operationId, crash2Ref.operationId)
  assert.equal(asObject(asObject(asObject(oversizedFact.result).settlement).workload).outcome, 'completed_by_verified_receipt_before_crash')
})

test('held_restart direct_stopped_records fallback verifies mixed calculation states when predecessor baseline lacks calculations through replay', rootLane, async t => {
  const root = await fs.promises.mkdtemp(path.join(os.tmpdir(), 'rh-held-restart-direct-'))
  t.after(() => fs.promises.rm(root, { recursive: true, force: true }))
  // Note: unloadedNativeFamily derives codex-home as path.join(path.dirname(path.dirname(runtime_dir)), 'codex-home').
  const runtime = path.join(root, 'mission', 'runtime')
  const donorRelease = '0000000000000000000000000000000000000000'
  const donorRoot = path.join(root, 'releases', donorRelease)
  const boundaryFile = path.join(donorRoot, 'systems/workstation_control/packages/codex-thread-core/dist/boundary.js')
  const hostFile = path.join(donorRoot, 'systems/workstation_control/services/rh-mission-host/dist/participant-host.js')
  await fs.promises.mkdir(path.dirname(boundaryFile), { recursive: true, mode: 0o755 })
  await fs.promises.mkdir(path.dirname(hostFile), { recursive: true, mode: 0o755 })
  await fs.promises.writeFile(boundaryFile, "throw new Error('complete historical custody requires the immediately preceding closed Session and its actual final cut')\n", { mode: 0o644 })
  await fs.promises.writeFile(hostFile, "this.boundaries.get(executionId)?.restoreClosedManagedCustody(threadId, Object.values(execution.closedNativeCustodies), null)\nconst content = await callbacks.onManagedParticipantIdentityMaterialized(identity)\n", { mode: 0o644 })

  const live = await readLiveCgroupIdentity()
  const bound = { mission_id: 'mission.example.bsd.fixture1', workspace_root: path.join(root, 'workspace'), release_sha: donorRelease }
  const execId = randomUUID(), threadId = randomUUID()
  const custody0 = 'custody-closed-0', custody1 = 'custody-crash-1', custody2 = 'custody-crash-2', custody3 = 'custody-unloaded-3', custody4 = 'custody-held-4'
  const ex = execution(root, execId, threadId, custody0)
  ex.nativeHelpers = {}
  const instrOwner = path.join(donorRoot, 'docs', 'systems', 'mathematical_research', 'Instructions')
  await fs.promises.mkdir(instrOwner, { recursive: true })
  for (const name of ['AGENTS.md', 'Researcher.md']) {
    await fs.promises.writeFile(path.join(instrOwner, name), 'Canonical fixture source: ' + name)
  }
  const instructions = resolveParticipantInstructions(donorRoot, ex.role)
  ex.request = { ...ex.request, instructionHierarchy: instructions.instructionHierarchy,
    developerInstructions: [...instructions.roleInstructions, ex.request.developerInstructions].join('\n') }
  await fs.promises.mkdir(ex.workspaceRoot, { recursive: true, mode: 0o755 })
  await fs.promises.mkdir(path.join(runtime, 'participant-communications'), { recursive: true, mode: 0o700 })
  await new ParticipantDirectionCustody(path.join(runtime, 'participant-directions'), bound.mission_id).pending()

  const controlDir = path.join(runtime, 'participant-control')
  const forbidden = async (): Promise<never> => { throw new Error('staging recovery cannot run a worker') }
  const unloadedFailure = { outcome: 'unresolved', execution_id: ex.executionId, phase: 'suspending', site: 'hold_native', error_class: 'JsonRpcResponseError' }
  const control = new ParticipantControl({ directory: controlDir, binding: bound, accountBinding: 'fixture', owners: {
    stop: async () => ({ state: 'pending', result: { participant_quiescence: null, participants: { failure: unloadedFailure } } }),
    prepareResume: forbidden, prepareRecoverySource: forbidden,
    reconcileOperation: forbidden, readCapacity: forbidden, readAllowance: forbidden } })
  t.after(() => control.close())
  await control.execute({ operation: 'pause', operation_id: pauseId, binding: bound, input: { reason: 'operator', detail: 'Operator hold' } })
  const pause = await readStoppedParticipantControl(controlDir, bound, pauseId)
  const calcDir = path.join(runtime, 'participant-calculations')

  // 1) calc-retired: retired via c0 contained_pending_outputs unavailable_calculations -> verified_material_retirement!
  const retiredPlan = makeCalcPlan(ex.workspaceRoot, 'calc-retired')
  const retiredTarget = { ...binding(ex), turnId: 'turn-ret', itemId: 'item-ret', processId: '61001' }
  const retiredFiles = [{ path: path.join(ex.workspaceRoot, 'retired.out'), size: 16, identity: hash('retired-out') }]
  const retiredFilePins = retiredFiles.map(f => ({ ...f, dev: 1, ino: 1002, mtimeMs: 1700000000000, ctimeMs: 1700000000000 }))
  const retiredReceipt = {
    schemaVersion: 'workstation_control.rh_calculation_state.v1' as const,
    calculationId: retiredPlan.calculationId, runToken: retiredPlan.runToken,
    sourceIdentity: retiredPlan.source.identity, parameters: retiredPlan.parameters, inputs: [],
    revision: 1, disposition: 'completed' as const, exitCode: 0, progress: { done: 1 },
    files: retiredFiles, continuation: null, resumedFrom: null, resumedMaterials: null,
  }
  const retiredObs: CalculationRecord['observation'] = {
    state: 'pending', reason: 'calculation_workload_receipt_or_material_missing', disposition: 'unresolved',
    target: retiredTarget, receipt: null, files: [],
    settlement: { source: 'original_native_command_owner', descendantStatus: 'settled' },
    nativeOutcome: {
      executionId: ex.executionId, custodyId: custody0, operationId: 'poll-ret', state: 'completed', reason: null,
      result: { itemId: retiredTarget.itemId, turnId: retiredTarget.turnId, processId: retiredTarget.processId,
        totalOutputBytes: 0, omittedOutputBytes: 0, outputScope: 'retained_head_tail_snapshot',
        outputOwner: 'original_native_operation', exited: true, exitCode: 0, controlApplied: false,
        descendantStatus: 'settled', error: null, snapshotMode: 'current', sourceCommandMatches: true },
    },
  }
  const retiredRecord: CalculationRecord = {
    schemaVersion: 'workstation_control.rh_calculation_custody.v1', missionId: bound.mission_id,
    registrationOperationId: 'reg-retired', registeredBy: binding(ex), workspaceRoot: ex.workspaceRoot,
    plan: retiredPlan, launchScope: { custodyId: custody0, afterCommandSequence: 0 }, scopeTransitions: [],
    target: retiredTarget, createdAt: '2026-11-30T09:00:00.000Z',
    admission: { state: 'supported', planDigest: calculationPlanDigest(retiredPlan), evidence: { owner: 'fixture' } },
    stop: null, observation: retiredObs, retainedTerminal: { receipt: retiredReceipt, files: retiredFilePins },
  }
  await writeSealedCalcRecord(calcDir, retiredRecord)

  // Step A: Apply c0 (non-lost contained_pending_outputs with unavailable_calculations: ['calc-retired'] and a failed command in custody0).
  const c0Rollout = path.join(root, `rollout-2026-11-30T09-30-00-${threadId}.jsonl`)
  await fs.promises.writeFile(c0Rollout, JSON.stringify({ type: 'session_meta', payload: { id: threadId } }) + '\n', { mode: 0o644 })
  const c0RolloutStat = await fs.promises.stat(c0Rollout)
  const c0ObsAt = '2026-11-30T09:50:00.000Z', c0BeforeAt = '2026-11-30T09:55:00.000Z', c0AfterAt = '2026-11-30T10:00:00.000Z'
  const c0Native: JsonObject = {
    executionId: ex.executionId, threadId, mode: 'goal', freshness: 'fresh', lifecycle: 'suspended', observedAt: c0ObsAt,
    threadStatus: { type: 'idle' }, latestTurn: { id: 'turn-ret', status: 'completed' }, activeTurnId: null,
    pendingOwnerOperations: 0, uncertainInputs: [], readErrors: [], commandCoverage: 'connection_lifetime',
    commands: [
      { itemId: retiredTarget.itemId, turnId: retiredTarget.turnId, processId: retiredTarget.processId, status: 'completed', exitCode: 0, descendantStatus: 'settled' },
      { itemId: 'item-closed-fail', turnId: 'turn-closed-fail', processId: '61002', status: 'failed', exitCode: 2, descendantStatus: 'settled' },
    ],
    internalHelpers: [], goalStatus: 'paused',
    control: { executionId: ex.executionId, custodyId: custody0, helpersCoverage: 'current_family_incarnation', helperMembers: [], helperGeneration: 0,
      held: true, admittedToolCalls: [], unresolvedCodeModeExecutions: [], admittedTools: 0, activeInference: 0, activeOwnerOperations: 0,
      waitingInference: 0, blockedTools: 0, familyAdmittedTools: 0, familyActiveInference: 0, familyActiveOwnerOperations: 0, familyWaitingInference: 0, commandSequence: 2 },
  }
  ex.phase = 'suspending'
  ex.lastNativeState = {
    state: 'parked', pause_operation_id: pauseId, participant: c0Native,
    calculations: { status: 'pending', command_coverage: 'connection_lifetime', observed_at: c0ObsAt,
      unregistered_pending_commands: [], unresolved_native_helpers: [],
      calculations: [{ calculation_id: retiredPlan.calculationId, ...retiredObs }] },
    nativeOutputs: { status: 'ready', execution_id: ex.executionId, receipts: [], pending: [] },
  }
  const reloadStore = async () => {
    const s = new ParticipantStateStore(path.join(runtime, 'participants.json'), bound.mission_id)
    await s.load()
    return s
  }
  const store = await reloadStore()
  await store.update(state => { state.executions = { [ex.executionId]: ex } })
  const c0Init = await store.readStoppedRecoveryState()
  const c0MainPid = 5200
  const c0Processes: JsonObject[] = [
    { pid: c0MainPid, ppid: 1, uid: 999, exe: '/usr/bin/node', cwd: donorRoot, start_ticks: 1000, canonical_fds: [] },
    { pid: c0MainPid + 1, ppid: c0MainPid, uid: 999, exe: '/usr/bin/python3', cwd: donorRoot, start_ticks: 1010, canonical_fds: [],
      bridge_binding: { script: path.join(donorRoot, 'scripts/tools/rh_mission.py'), operation: 'host-bridge-worker',
        parent_pid: c0MainPid, mission_id: bound.mission_id, workspace_root: bound.workspace_root, runtime_dir: runtime, project_id: 'bsd' } },
    { pid: c0MainPid + 2, ppid: c0MainPid, uid: 999, exe: path.join(donorRoot, RELEASE_CODEX_CLI_RELATIVE_PATH), cwd: runtime,
      start_ticks: 1020, start_unix_ms: Date.parse('2026-11-30T09:00:00.000Z'),
      permission_profile_id: missionPermissionProfileId(bound.mission_id, bound.release_sha), workspace_root: ex.workspaceRoot,
      canonical_fds: [{ fd: 3, path: c0Rollout, device: c0RolloutStat.dev, inode: c0RolloutStat.ino, bytes: c0RolloutStat.size }] },
  ]
  const c0Scope = await makeCommandScopeFixture({
    ...live, inv: '44444444444444444444444444444444', mainPid: c0MainPid, processes: c0Processes, beforeAt: c0BeforeAt, afterAt: c0AfterAt,
  })
  const c0Row: JsonObject = {
    ...ex, lastNativeState: structuredClone(ex.lastNativeState),
    requestBindingMetadata: participantRequestBindingMetadata(ex.request),
    pending_native_output_collections: [], native_helpers: [],
  }
  const c0Status: JsonObject = {
    result: {
      binding: bound, state: { pauses: pause.state.pauses, revision: pause.state.revision },
      host: { recovery: { status: 'ready' }, retained_readers: [],
        participants: { restriction_active: true, stopping: true, unresolved_material_custody: [],
          pending_direction_operations: [], executions: [c0Row] } },
    },
  }
  const c0Res = await applyStoppedParticipantRecovery({
    schema_version: 'workstation_control.rh_stopped_participant_recovery_request.v1', ...bound,
    runtime_dir: runtime, operation_id: randomUUID(), participant_index_sha256: c0Init.participantIndexSha256,
    anchor_execution_id: ex.executionId,
    original_pause: { operation_id: pauseId, revision: pause.state.revision, state_sha256: pause.stateSha256, operation_sha256: pause.operationSha256 },
    contained_pending_outputs: {
      status: await seal(root, 'c0-status.json', c0Status),
      processes_before: await seal(root, 'c0-before.json', c0Scope.before),
      processes_after: await seal(root, 'c0-after.json', c0Scope.after),
      service_scope: await seal(root, 'c0-scope.json', c0Scope.scope),
      cells: [],
      unavailable_calculations: [{ execution_id: ex.executionId, calculation_id: retiredPlan.calculationId }],
    },
    input_reconciliations: [], collection_reconciliations: [],
  })
  assert.equal(c0Res.status, 'completed')

  // Write remaining calculations for all fallback branches:
  // 2) calc-stopped: stopped with retainedTerminal.
  const stoppedPlan = makeCalcPlan(ex.workspaceRoot, 'calc-stopped')
  const stoppedTarget = { ...binding(ex), turnId: 'turn-s', itemId: 'item-s', processId: '61003' }
  const stoppedFiles = [{ path: path.join(ex.workspaceRoot, 'stopped.out'), size: 12, identity: hash('stopped-out') }]
  const stoppedFilePins = stoppedFiles.map(f => ({ ...f, dev: 1, ino: 1003, mtimeMs: 1700000000000, ctimeMs: 1700000000000 }))
  const stoppedReceipt = {
    schemaVersion: 'workstation_control.rh_calculation_state.v1' as const,
    calculationId: stoppedPlan.calculationId, runToken: stoppedPlan.runToken,
    sourceIdentity: stoppedPlan.source.identity, parameters: stoppedPlan.parameters, inputs: [],
    revision: 1, disposition: 'completed' as const, exitCode: 0, progress: { done: 1 },
    files: stoppedFiles, continuation: null, resumedFrom: null, resumedMaterials: null,
  }
  const stoppedObs: CalculationRecord['observation'] = {
    state: 'stopped', reason: 'terminal_workload_state_verified', disposition: 'completed',
    target: stoppedTarget, receipt: stoppedReceipt, files: stoppedFilePins, nativeOutcome: null,
    settlement: { source: 'original_native_command_owner', descendantStatus: 'settled' },
  }
  await writeSealedCalcRecord(calcDir, {
    schemaVersion: 'workstation_control.rh_calculation_custody.v1', missionId: bound.mission_id,
    registrationOperationId: 'reg-stopped', registeredBy: binding(ex), workspaceRoot: ex.workspaceRoot,
    plan: stoppedPlan, launchScope: { custodyId: custody0, afterCommandSequence: 0 }, scopeTransitions: [],
    target: stoppedTarget, createdAt: '2026-11-30T09:05:00.000Z',
    admission: { state: 'supported', planDigest: calculationPlanDigest(stoppedPlan), evidence: { owner: 'fixture' } },
    stop: null, observation: stoppedObs, retainedTerminal: { receipt: stoppedReceipt, files: stoppedFilePins },
  })

  // 3) calc-hist: already observed historical_terminal.
  const histPlan = makeCalcPlan(ex.workspaceRoot, 'calc-hist')
  const histTarget = { ...binding(ex), turnId: 'turn-h', itemId: 'item-h', processId: '61004' }
  const histObs: CalculationRecord['observation'] = {
    state: 'historical_terminal', reason: 'historical_terminal_material_unavailable', disposition: 'unresolved',
    target: histTarget, receipt: null, files: [],
    settlement: { source: 'original_native_command_owner', descendantStatus: 'settled' },
    nativeOutcome: {
      executionId: ex.executionId, custodyId: custody0, operationId: 'poll-hist', state: 'completed', reason: null,
      result: { itemId: histTarget.itemId, turnId: histTarget.turnId, processId: histTarget.processId,
        totalOutputBytes: 0, omittedOutputBytes: 0, outputScope: 'retained_head_tail_snapshot',
        outputOwner: 'original_native_operation', exited: true, exitCode: 0, controlApplied: false,
        descendantStatus: 'settled', error: null, snapshotMode: 'current', sourceCommandMatches: true },
    },
  }
  await writeSealedCalcRecord(calcDir, {
    schemaVersion: 'workstation_control.rh_calculation_custody.v1', missionId: bound.mission_id,
    registrationOperationId: 'reg-hist', registeredBy: binding(ex), workspaceRoot: ex.workspaceRoot,
    plan: histPlan, launchScope: { custodyId: custody0, afterCommandSequence: 0 }, scopeTransitions: [],
    target: histTarget, createdAt: '2026-11-30T09:06:00.000Z',
    admission: { state: 'supported', planDigest: calculationPlanDigest(histPlan), evidence: { owner: 'fixture' } },
    stop: null, observation: histObs, retainedTerminal: null,
  })

  // 4) calc-closed-failed: failed_without_receipt in non-lost closed custody0 -> prior_closed_failed_without_receipt!
  const closedFailedPlan = makeCalcPlan(ex.workspaceRoot, 'calc-closed-failed')
  const closedFailedTarget = { ...binding(ex), turnId: 'turn-closed-fail', itemId: 'item-closed-fail', processId: '61002' }
  const closedFailedObs: CalculationRecord['observation'] = {
    state: 'pending', reason: 'calculation_workload_receipt_or_material_missing', disposition: 'unresolved',
    target: closedFailedTarget, receipt: null, files: [],
    settlement: { source: 'original_native_command_owner', descendantStatus: 'settled' },
    nativeOutcome: {
      executionId: ex.executionId, custodyId: custody0, operationId: 'poll-closed-fail', state: 'completed', reason: null,
      result: { itemId: closedFailedTarget.itemId, turnId: closedFailedTarget.turnId, processId: closedFailedTarget.processId,
        totalOutputBytes: 0, omittedOutputBytes: 0, outputScope: 'retained_head_tail_snapshot',
        outputOwner: 'original_native_operation', exited: true, exitCode: 2, controlApplied: false,
        descendantStatus: 'settled', error: null, snapshotMode: 'current', sourceCommandMatches: true },
    },
  }
  await writeSealedCalcRecord(calcDir, {
    schemaVersion: 'workstation_control.rh_calculation_custody.v1', missionId: bound.mission_id,
    registrationOperationId: 'reg-closed-failed', registeredBy: binding(ex), workspaceRoot: ex.workspaceRoot,
    plan: closedFailedPlan, launchScope: { custodyId: custody0, afterCommandSequence: 0 }, scopeTransitions: [],
    target: closedFailedTarget, createdAt: '2026-11-30T09:07:00.000Z',
    admission: { state: 'supported', planDigest: calculationPlanDigest(closedFailedPlan), evidence: { owner: 'fixture' } },
    stop: null, observation: closedFailedObs, retainedTerminal: null,
  })

  // 5) calc-earlier-lost: completed_by_receipt in crash 1 (custody1).
  const earlierPlan = makeCalcPlan(ex.workspaceRoot, 'calc-earlier-lost')
  const earlierRecord: CalculationRecord = {
    schemaVersion: 'workstation_control.rh_calculation_custody.v1', missionId: bound.mission_id,
    registrationOperationId: 'reg-earlier', registeredBy: binding(ex), workspaceRoot: ex.workspaceRoot,
    plan: earlierPlan, launchScope: { custodyId: custody1, afterCommandSequence: 0 }, scopeTransitions: [],
    target: null, createdAt: '2026-12-01T13:00:00.000Z',
    admission: { state: 'supported', planDigest: calculationPlanDigest(earlierPlan), evidence: { owner: 'fixture' } },
    stop: null, observation: null, retainedTerminal: null,
  }
  const earlierRegSha = await writeSealedCalcRecord(calcDir, earlierRecord)
  const earlierCheck: JsonObject = {
    calculation_id: earlierPlan.calculationId, execution_id: ex.executionId, participant_id: ex.participantId,
    native_thread_id: threadId, workspace_root: ex.workspaceRoot,
    registration_operation_id: earlierRecord.registrationOperationId, registered_at: earlierRecord.createdAt,
    source_identity: earlierPlan.source.identity, source_reference: earlierPlan.source.reference,
    receipt_path: earlierPlan.stateReceiptPath, plan_sha256: earlierRecord.admission.planDigest,
    launch_scope: earlierRecord.launchScope, registration_sha256: earlierRegSha, registration: { sha256: earlierRegSha },
    original_managed_terminal: null, original_native_target: null, original_native_observation: null,
    outcome: 'completed_by_receipt',
    files: [{ path: path.join(ex.workspaceRoot, 'earlier.out'), bytes: 42, sha256: hash('earlier-out') }],
    receipt: { path: earlierPlan.stateReceiptPath, bytes: 88, sha256: hash('earlier-receipt') },
    receipt_sha256: hash('earlier-receipt'), receipt_exit_code: 0, completed_units: 4, total_units: 4,
  }

  // 6) calc-unverified-not-launched: not_launched_before_crash with admission.state === 'unverified' in crash 2 (custody2).
  const unlaunchedPlan = makeCalcPlan(ex.workspaceRoot, 'calc-unverified-not-launched')
  const unlaunchedObs: CalculationRecord['observation'] = {
    state: 'not_launched', reason: 'complete_held_interval_without_launch', disposition: 'unresolved',
    target: null, receipt: null, files: [], settlement: null, nativeOutcome: null,
  }
  const unlaunchedRecord: CalculationRecord = {
    schemaVersion: 'workstation_control.rh_calculation_custody.v1', missionId: bound.mission_id,
    registrationOperationId: 'reg-unverified', registeredBy: binding(ex), workspaceRoot: ex.workspaceRoot,
    plan: unlaunchedPlan, launchScope: { custodyId: custody2, afterCommandSequence: 0 }, scopeTransitions: [],
    target: null, createdAt: '2026-12-02T14:00:00.000Z',
    admission: { state: 'unverified', planDigest: calculationPlanDigest(unlaunchedPlan), evidence: { reason: 'actual_demonstration_original_unavailable' } },
    stop: null, observation: unlaunchedObs, retainedTerminal: null,
  }
  const unlaunchedRegSha = await writeSealedCalcRecord(calcDir, unlaunchedRecord)
  const unlaunchedCheck: JsonObject = {
    calculation_id: unlaunchedPlan.calculationId, execution_id: ex.executionId, participant_id: ex.participantId,
    native_thread_id: threadId, workspace_root: ex.workspaceRoot,
    registration_operation_id: unlaunchedRecord.registrationOperationId, registered_at: unlaunchedRecord.createdAt,
    source_identity: unlaunchedPlan.source.identity, source_reference: unlaunchedPlan.source.reference,
    receipt_path: unlaunchedPlan.stateReceiptPath, plan_sha256: unlaunchedRecord.admission.planDigest,
    launch_scope: unlaunchedRecord.launchScope, registration_sha256: unlaunchedRegSha, registration: { sha256: unlaunchedRegSha },
    original_managed_terminal: null, original_native_target: null,
    original_native_observation: unlaunchedObs as unknown as JsonObject,
    outcome: 'not_launched_before_crash', receipt_absent: true, receipt_sha256: null,
  }

  // 4) calc-completed-oversized-before-crash: registered in crash 2 (custody2), exited 0 with >64 KiB receipt rejected before crash.
  const oversizedPlan = makeCalcPlan(ex.workspaceRoot, 'calc-completed-oversized-before-crash')
  const oversizedTarget = { ...binding(ex), turnId: 'turn-ov', itemId: 'item-ov', processId: '41099' }
  const oversizedOutPath = path.join(ex.workspaceRoot, 'oversized-out.json')
  const oversizedPayload = '{"done":true}\n'
  await fs.promises.writeFile(oversizedOutPath, oversizedPayload, { mode: 0o600 })
  const oversizedPayloadSha = hash(oversizedPayload)
  const oversizedReceiptFiles = [{ path: oversizedOutPath, size: Buffer.byteLength(oversizedPayload), identity: 'sha256:' + oversizedPayloadSha }]
  const oversizedReceiptBody = {
    schemaVersion: 'workstation_control.rh_calculation_state.v1',
    calculationId: oversizedPlan.calculationId, runToken: oversizedPlan.runToken,
    sourceIdentity: oversizedPlan.source.identity, parameters: oversizedPlan.parameters, inputs: oversizedPlan.inputs,
    revision: 1, disposition: 'completed', exitCode: 0,
    progress: { completed: 316, total: 316, padding: 'p'.repeat(70 * 1024) },
    files: oversizedReceiptFiles, continuation: null, resumedFrom: null, resumedMaterials: null,
  }
  const oversizedReceiptBytes = Buffer.from(JSON.stringify(oversizedReceiptBody), 'utf8')
  assert.ok(oversizedReceiptBytes.length > 64 * 1024)
  await fs.promises.writeFile(oversizedPlan.stateReceiptPath, oversizedReceiptBytes, { mode: 0o600 })
  const oversizedReceiptSha = createHash('sha256').update(oversizedReceiptBytes).digest('hex')
  const oversizedObs: CalculationRecord['observation'] = {
    state: 'pending', reason: 'calculation_metadata_file_invalid', disposition: 'unresolved',
    target: oversizedTarget, receipt: null, files: [],
    settlement: { source: 'original_native_command_owner', descendantStatus: 'settled' },
    nativeOutcome: {
      executionId: ex.executionId, custodyId: custody2, operationId: 'poll-ov', state: 'completed', reason: null,
      result: { itemId: oversizedTarget.itemId, turnId: oversizedTarget.turnId, processId: oversizedTarget.processId,
        totalOutputBytes: 0, omittedOutputBytes: 0, outputScope: 'retained_head_tail_snapshot',
        outputOwner: 'original_native_operation', exited: true, exitCode: 0, controlApplied: false,
        descendantStatus: 'settled', error: null, snapshotMode: 'current', sourceCommandMatches: true },
    },
  }
  const oversizedRecord: CalculationRecord = {
    schemaVersion: 'workstation_control.rh_calculation_custody.v1', missionId: bound.mission_id,
    registrationOperationId: 'reg-oversized', registeredBy: binding(ex), workspaceRoot: ex.workspaceRoot,
    plan: oversizedPlan, launchScope: { custodyId: custody2, afterCommandSequence: 1 }, scopeTransitions: [],
    target: oversizedTarget, createdAt: '2026-12-02T14:05:00.000Z',
    admission: { state: 'supported', planDigest: calculationPlanDigest(oversizedPlan), evidence: { owner: 'fixture' } },
    stop: null, observation: oversizedObs, retainedTerminal: null,
  }
  const oversizedRegSha = await writeSealedCalcRecord(calcDir, oversizedRecord)
  const oversizedCheck: JsonObject = {
    calculation_id: oversizedPlan.calculationId, execution_id: ex.executionId, participant_id: ex.participantId,
    native_thread_id: threadId, workspace_root: ex.workspaceRoot,
    registration_operation_id: oversizedRecord.registrationOperationId, registered_at: oversizedRecord.createdAt,
    source_identity: oversizedPlan.source.identity, source_reference: oversizedPlan.source.reference,
    receipt_path: oversizedPlan.stateReceiptPath, plan_sha256: oversizedRecord.admission.planDigest,
    launch_scope: oversizedRecord.launchScope, registration_sha256: oversizedRegSha, registration: { sha256: oversizedRegSha },
    original_managed_terminal: null, original_native_target: oversizedTarget as unknown as JsonObject,
    original_native_observation: oversizedObs as unknown as JsonObject,
    outcome: 'completed_by_verified_receipt_before_crash',
    receipt: { path: oversizedPlan.stateReceiptPath, bytes: oversizedReceiptBytes.length, sha256: oversizedReceiptSha },
    receipt_sha256: oversizedReceiptSha, receipt_exit_code: 0,
    completed_units: 316, total_units: 316,
    files: [{ path: oversizedOutPath, bytes: Buffer.byteLength(oversizedPayload), sha256: oversizedPayloadSha }],
  }

  // Step B: Apply Crash 1 (custody1) and Crash 2 (custody2).
  const crashLastState = (observedAt: string, calcReports: JsonObject[]): JsonObject => ({
    state: 'retained_execution', pause_operation_id: pauseId,
    participant: {
      executionId: ex.executionId, threadId, mode: 'goal', freshness: 'fresh', lifecycle: 'parking', observedAt,
      threadStatus: { type: 'idle' }, latestTurn: { id: randomUUID(), status: 'completed' }, activeTurnId: null,
      pendingOwnerOperations: 0, uncertainInputs: [], readErrors: [], commands: [], commandCoverage: 'recovered_partial',
      internalHelpers: [], goalStatus: 'paused',
      control: { executionId: ex.executionId, custodyId: randomUUID(), helpersCoverage: 'current_family_incarnation', helperMembers: [], helperGeneration: 0,
        held: true, admittedToolCalls: [], unresolvedCodeModeExecutions: [], admittedTools: 0, activeInference: 0, activeOwnerOperations: 0,
        waitingInference: 0, blockedTools: 0, familyAdmittedTools: 0, familyActiveInference: 0, familyActiveOwnerOperations: 0, familyWaitingInference: 0, commandSequence: 0 },
    },
    calculations: { status: 'pending', command_coverage: 'recovered_partial', observed_at: observedAt,
      unregistered_pending_commands: [], unresolved_native_helpers: [], calculations: calcReports },
    nativeOutputs: { status: 'pending', execution_id: ex.executionId, receipts: [], pending: [{ reason: 'native_execution_read_not_current' }] },
  })
  const pendingCalcReport = (calculationId: string): JsonObject => ({
    calculation_id: calculationId, state: 'pending', reason: 'original_command_coverage_incomplete', disposition: 'unresolved',
    target: null, nativeOutcome: null, settlement: null, receipt: null, files: [],
  })

  for (const [custodyId, origInv, maintInv, obsAt, aftAt, checkRows, calcReports] of [
    [custody1, 'aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa', '55555555555555555555555555555555', '2026-12-01T14:00:00.000Z', '2026-12-01T14:00:10.000Z',
      [earlierCheck], [pendingCalcReport(String(earlierCheck.calculation_id))]],
    [custody2, 'bbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbb', '66666666666666666666666666666666', '2026-12-02T14:15:00.000Z', '2026-12-02T14:15:10.000Z',
      [unlaunchedCheck, oversizedCheck], [pendingCalcReport(String(unlaunchedCheck.calculation_id)), { ...pendingCalcReport(String(oversizedCheck.calculation_id)), target: oversizedTarget }]],
  ] as const) {
    const s = await reloadStore()
    await s.update(state => {
      const cur = state.executions[ex.executionId]!
      cur.nativeCustodyId = custodyId
      cur.phase = 'suspending'
      cur.failure = { outcome: 'unresolved', execution_id: ex.executionId, phase: 'running', site: 'recover_native_participant', error_class: 'Error',
        source_locations: [{ module: 'codex-thread-core/boundary', line: 1, column: 1 }, { module: 'participant-host', line: 1, column: 1 }, { module: 'participant-host', line: 2, column: 1 }] }
      cur.lastNativeState = crashLastState(obsAt, [...calcReports])
    })
    const init = await s.readStoppedRecoveryState()
    const manifest = await writeCrashMaintenanceFixture(runtime, bound, { boot_id: live.liveBootUuid, maintenance_invocation: maintInv },
      [{ epoch_id: ex.executionId, thread_id: threadId }])
    const res = await applyStoppedParticipantRecovery({
      schema_version: 'workstation_control.rh_stopped_participant_recovery_request.v1', ...bound,
      runtime_dir: runtime, operation_id: randomUUID(), participant_index_sha256: init.participantIndexSha256,
      anchor_execution_id: ex.executionId,
      original_pause: { operation_id: pauseId, revision: pause.state.revision, state_sha256: pause.stateSha256, operation_sha256: pause.operationSha256 },
      crashed_service: {
        ...manifest, source_release_root: donorRoot,
        physical_scope: await seal(root, `${custodyId}-scope.json`, makeCrashScopeSource({
          ...live, donorRelease, originalInv: origInv, maintInv, observedAt: obsAt, afterAt: aftAt,
        })),
        calculation_custody: await seal(root, `${custodyId}-calcs.json`, {
          schema_version: 'workstation_control.rh_stopped_calculation_evidence.v1', mission_id: bound.mission_id, release_sha: bound.release_sha,
          checks: [...checkRows],
        }),
      },
      input_reconciliations: [], collection_reconciliations: [],
    })
    assert.equal(res.status, 'completed')
  }

  // Step C: Apply c3 (unloaded contained_pending_outputs) -> creates latest lostSession custody3 whose baseline.lastNativeState has NO .calculations!
  const uStartMs = Date.parse('2026-12-02T14:20:00.000Z')
  const uLastObsAt = '2026-12-02T14:22:00.000Z', uEventAt = '2026-12-02T14:23:00.000Z', uSentAt = '2026-12-02T14:24:00.000Z'
  const uRejAt = '2026-12-02T14:24:05.000Z', uBeforeAt = '2026-12-02T14:25:00.000Z', uAfterAt = '2026-12-02T14:30:00.000Z'
  const uIncarnation = randomUUID()
  const uObsDir = path.join(runtime, 'observations', uIncarnation)
  await fs.promises.mkdir(uObsDir, { recursive: true, mode: 0o700 })
  const uErrBytes = Buffer.from('thread not found: ' + threadId, 'utf8')
  const uErrSha = hash(uErrBytes)
  const uContentId = hash('err-content-1')
  const uErrPath = path.join(uObsDir, `content.${uContentId}.2.0-${uErrBytes.length}.txt`)
  await fs.promises.writeFile(uErrPath, uErrBytes, { mode: 0o600 })
  const uSentRow = Buffer.from(JSON.stringify({
    sequence: 1, incarnation: uIncarnation, source_method: 'thread/managed/control', phase: 'received', received_at: uSentAt,
    identity: { thread_id: threadId, epoch_id: ex.executionId, mission_id: bound.mission_id, operation_id: 'req-1' },
    details: { stage: 'request_dispatch' },
  }) + '\n', 'utf8')
  const uRejRow = Buffer.from(JSON.stringify({
    sequence: 2, incarnation: uIncarnation, source_method: 'thread/managed/control', phase: 'rejected', received_at: uRejAt,
    identity: { thread_id: threadId, epoch_id: ex.executionId, mission_id: bound.mission_id, operation_id: 'req-1' },
    caused_by: { incarnation: uIncarnation, sequence: 1 },
    details: { code: 'native_request_failed', actual: -32600 },
    content: [{ field: 'error', complete: true, incarnation: uIncarnation, revision: 2, start_byte: 0, end_byte: uErrBytes.length,
      total_bytes: uErrBytes.length, sha256: uErrSha, content_id: uContentId }],
  }) + '\n', 'utf8')
  const uSegBytes = Buffer.concat([uSentRow, uRejRow])
  const uSegPath = path.join(uObsDir, 'segment.1.2.jsonl')
  await fs.promises.writeFile(uSegPath, uSegBytes, { mode: 0o600 })
  const uSegSha = hash(uSegBytes)

  const uRolloutDir = path.join(root, 'codex-home', 'sessions', '2026', '12', '02')
  await fs.promises.mkdir(uRolloutDir, { recursive: true, mode: 0o755 })
  const uRolloutPath = path.join(uRolloutDir, `rollout-2026-12-02T14-20-00-${threadId}.jsonl`)
  const uRolloutLines = [
    JSON.stringify({ timestamp: '2026-12-02T14:20:00.000Z', type: 'session_meta', payload: { id: threadId, parent_thread_id: null } }) + '\n',
    JSON.stringify({ timestamp: uEventAt, type: 'event_msg', payload: { type: 'thread_goal_updated', threadId, goal: { threadId, status: 'active', objective: ex.request.objective } } }) + '\n',
    JSON.stringify({ timestamp: uEventAt, type: 'event_msg', payload: { type: 'task_started', turn_id: 'u-turn-1' } }) + '\n',
    JSON.stringify({ timestamp: uEventAt, type: 'event_msg', payload: { type: 'task_complete', turn_id: 'u-turn-1' } }) + '\n',
    JSON.stringify({ timestamp: uEventAt, type: 'event_msg', payload: { type: 'thread_goal_updated', threadId, goal: { threadId, status: 'paused', objective: ex.request.objective } } }) + '\n',
  ]
  const uRolloutBuf = Buffer.concat(uRolloutLines.map(l => Buffer.from(l, 'utf8')))
  await fs.promises.writeFile(uRolloutPath, uRolloutBuf, { mode: 0o644 })
  const uRolloutStat = await fs.promises.stat(uRolloutPath)
  let pos = 0
  const uProjected = [
    { type: 'session_meta', at: '2026-12-02T14:20:00.000Z', thread_id: threadId, parent_thread_id: null },
    { type: 'thread_goal_updated', at: uEventAt, thread_id: threadId, goal_status: 'active', objective_sha256: hash(ex.request.objective!) },
    { type: 'task_started', at: uEventAt, turn_id: 'u-turn-1' },
    { type: 'task_complete', at: uEventAt, turn_id: 'u-turn-1' },
    { type: 'thread_goal_updated', at: uEventAt, thread_id: threadId, goal_status: 'paused', objective_sha256: hash(ex.request.objective!) },
  ].map((rec, idx) => {
    const lineBuf = Buffer.from(uRolloutLines[idx]!, 'utf8')
    const out = { start_byte: pos, end_byte: pos + lineBuf.length, sha256: hash(lineBuf), ...rec }
    pos += lineBuf.length
    return out
  })

  const uStore = await reloadStore()
  await uStore.update(state => {
    const cur = state.executions[ex.executionId]!
    cur.nativeCustodyId = custody3
    cur.phase = 'suspending'
    cur.failure = { outcome: 'unresolved', execution_id: ex.executionId, phase: 'suspending', site: 'hold_native', error_class: 'JsonRpcResponseError' }
    // Unloaded baseline has raw native snapshot and NO .calculations property!
    cur.lastNativeState = {
      executionId: ex.executionId, threadId, mode: 'goal', lifecycle: 'active', observedAt: uLastObsAt,
      commandCoverage: 'connection_lifetime', pendingOwnerOperations: 0, uncertainInputs: [], readErrors: [],
      control: { executionId: ex.executionId, custodyId: custody3, helpersCoverage: 'current_family_incarnation',
        admittedTools: 0, activeInference: 0, activeOwnerOperations: 0,
        familyAdmittedTools: 0, familyActiveInference: 0, familyActiveOwnerOperations: 0 },
    }
  })
  const uInit = await uStore.readStoppedRecoveryState()
  const uSavedEx = uInit.state.executions[ex.executionId]!
  const uMainPid = 5300, uNativePid = 5302, uCodeModePid = 5303
  const uNativeExe = path.join(donorRoot, RELEASE_CODEX_CLI_RELATIVE_PATH)
  const uProcesses: JsonObject[] = [
    { pid: uMainPid, ppid: 1, uid: 999, exe: '/usr/bin/node', cwd: donorRoot, start_ticks: 1000, canonical_fds: [] },
    { pid: uMainPid + 1, ppid: uMainPid, uid: 999, exe: '/usr/bin/python3', cwd: donorRoot, start_ticks: 1010, canonical_fds: [],
      bridge_binding: { script: path.join(donorRoot, 'scripts/tools/rh_mission.py'), operation: 'host-bridge-worker',
        parent_pid: uMainPid, mission_id: bound.mission_id, workspace_root: bound.workspace_root, runtime_dir: runtime, project_id: 'bsd' } },
    { pid: uNativePid, ppid: uMainPid, uid: 999, exe: uNativeExe, cwd: runtime, start_ticks: 1020, start_unix_ms: uStartMs,
      permission_profile_id: missionPermissionProfileId(bound.mission_id, bound.release_sha), workspace_root: ex.workspaceRoot,
      canonical_fds: [],
      native_control_stdio: [
        { fd: 0, host_pid: uMainPid, host_fd: 10, inode: 70001, host_inode: 70002 },
        { fd: 1, host_pid: uMainPid, host_fd: 11, inode: 70003, host_inode: 70004 },
        { fd: 2, host_pid: uMainPid, host_fd: 12, inode: 70005, host_inode: 70006 },
      ] },
    { pid: uCodeModePid, ppid: uNativePid, uid: 999, exe: path.join(path.dirname(uNativeExe), 'codex-code-mode-host'), cwd: runtime,
      start_ticks: 1030, canonical_fds: [],
      code_mode_parent: { pid: uNativePid, start_ticks: 1020, workspace_root: ex.workspaceRoot, stdio: [
        { fd: 0, parent_fd: 20, inode: 71001 }, { fd: 1, parent_fd: 21, inode: 71002 }, { fd: 2, parent_fd: 22, inode: 71003 },
      ] } },
  ]
  const uScope = await makeCommandScopeFixture({
    ...live, inv: '77777777777777777777777777777777', mainPid: uMainPid, processes: uProcesses, beforeAt: uBeforeAt, afterAt: uAfterAt,
  })
  const uRow: JsonObject = {
    ...uSavedEx, lastNativeState: structuredClone(uSavedEx.lastNativeState),
    requestBindingMetadata: participantRequestBindingMetadata(uSavedEx.request),
    pending_native_output_collections: [], native_helpers: [],
  }
  const uStatusRef = await seal(root, 'u-status.json', {
    result: {
      binding: bound, state: { pauses: pause.state.pauses, revision: pause.state.revision },
      host: { recovery: { status: 'ready' }, retained_readers: [],
        participants: { restriction_active: true, stopping: true, unresolved_material_custody: [],
          pending_direction_operations: [], executions: [uRow] } },
    },
  })
  const uEvidenceRef = await seal(root, 'u-evidence.json', {
    schema_version: 'workstation_control.unloaded_native_family.v1',
    binding: bound, status_sha256: uStatusRef.sha256, original_pause_id: pauseId,
    execution_id: ex.executionId, native_thread_id: threadId, custody_id: custody3,
    native_pid: uNativePid, start_ticks: 1020,
    hold_failure: {
      incarnation: uIncarnation, operation_id: 'req-1',
      request: { ref: { path: uSegPath, sha256: uSegSha }, range: { start_byte: 0, end_byte: uSentRow.length, sha256: hash(uSentRow) }, row: uSentRow.toString('base64') },
      rejection: { ref: { path: uSegPath, sha256: uSegSha }, range: { start_byte: uSentRow.length, end_byte: uSegBytes.length, sha256: hash(uRejRow) }, row: uRejRow.toString('base64') },
      error: { ref: { path: uErrPath, sha256: uErrSha }, bytes_hex: uErrBytes.toString('hex') },
    },
    members: [{
      thread_id: threadId, parent_thread_id: null, custody_id: custody3, current_turns: ['u-turn-1'],
      rollout: { path: uRolloutPath, device: uRolloutStat.dev, inode: uRolloutStat.ino, bytes: uRolloutBuf.length, sha256: hash(uRolloutBuf) },
      records: uProjected,
    }],
  })
  const calcDirBak = calcDir + '.bak'
  await fs.promises.rename(calcDir, calcDirBak)
  await fs.promises.mkdir(calcDir, { mode: 0o700 })
  let uRes: JsonObject
  try {
    uRes = await applyStoppedParticipantRecovery({
      schema_version: 'workstation_control.rh_stopped_participant_recovery_request.v1', ...bound,
      runtime_dir: runtime, operation_id: randomUUID(), participant_index_sha256: uInit.participantIndexSha256,
      anchor_execution_id: ex.executionId,
      original_pause: { operation_id: pauseId, revision: pause.state.revision, state_sha256: pause.stateSha256, operation_sha256: pause.operationSha256 },
      contained_pending_outputs: {
        status: uStatusRef,
        processes_before: await seal(root, 'u-before.json', uScope.before),
        processes_after: await seal(root, 'u-after.json', uScope.after),
        service_scope: await seal(root, 'u-scope.json', uScope.scope),
        cells: [],
        unloaded: {
          execution_id: ex.executionId, native_thread_id: threadId, custody_id: custody3,
          native_pid: uNativePid, start_ticks: 1020, native_evidence: uEvidenceRef,
        },
      },
      input_reconciliations: [], collection_reconciliations: [],
    })
  } finally {
    await fs.promises.rm(calcDir, { recursive: true, force: true })
    await fs.promises.rename(calcDirBak, calcDir)
  }
  assert.equal(uRes.status, 'completed')

  // Step D: Advance execution to custody4 (held zero-command restart) and run held_restart!
  // Predecessor custody3 has NO .calculations in its baseline.lastNativeState -> triggers direct_stopped_records fallback!
  const heldRollout = path.join(root, `rollout-2026-12-02T14-35-00-${threadId}.jsonl`)
  await fs.promises.writeFile(heldRollout, JSON.stringify({ type: 'session_meta', payload: { id: threadId } }) + '\n', { mode: 0o644 })
  const heldRolloutStat = await fs.promises.stat(heldRollout)
  const hObsAt = '2026-12-02T14:40:00.000Z', hBeforeAt = '2026-12-02T14:42:00.000Z', hAfterAt = '2026-12-02T14:45:00.000Z'
  const hStore = await reloadStore()
  await hStore.update(state => {
    const cur = state.executions[ex.executionId]!
    cur.nativeCustodyId = custody4
    cur.phase = 'suspended'
    cur.failure = null
    cur.lastNativeState = {
      state: 'parked', pause_operation_id: pauseId,
      participant: {
        executionId: ex.executionId, threadId, mode: 'goal', freshness: 'fresh', lifecycle: 'suspended', observedAt: hObsAt,
        threadStatus: { type: 'idle' }, latestTurn: { id: randomUUID(), status: 'completed' }, activeTurnId: null,
        pendingOwnerOperations: 0, uncertainInputs: [], readErrors: [], commands: [], commandCoverage: 'connection_lifetime',
        internalHelpers: [], goalStatus: 'paused',
        control: { executionId: ex.executionId, custodyId: custody4, helpersCoverage: 'current_family_incarnation', helperMembers: [], helperGeneration: 0,
          held: true, admittedToolCalls: [], unresolvedCodeModeExecutions: [], admittedTools: 0, activeInference: 0, activeOwnerOperations: 0,
          waitingInference: 0, blockedTools: 0, familyAdmittedTools: 0, familyActiveInference: 0, familyActiveOwnerOperations: 0, familyWaitingInference: 0, commandSequence: 0 },
      },
    }
  })

  const heldInit = await hStore.readStoppedRecoveryState()
  const hMainPid = 5400
  const hProcesses: JsonObject[] = [
    { pid: hMainPid, ppid: 1, uid: 999, exe: '/usr/bin/node', cwd: donorRoot, start_ticks: 1000, canonical_fds: [] },
    { pid: hMainPid + 1, ppid: hMainPid, uid: 999, exe: '/usr/bin/python3', cwd: donorRoot, start_ticks: 1010, canonical_fds: [],
      bridge_binding: { script: path.join(donorRoot, 'scripts/tools/rh_mission.py'), operation: 'host-bridge-worker',
        parent_pid: hMainPid, mission_id: bound.mission_id, workspace_root: bound.workspace_root, runtime_dir: runtime, project_id: 'bsd' } },
    { pid: hMainPid + 2, ppid: hMainPid, uid: 999, exe: uNativeExe, cwd: runtime,
      start_ticks: 1020, start_unix_ms: Date.parse('2026-12-02T14:35:00.000Z'),
      permission_profile_id: missionPermissionProfileId(bound.mission_id, bound.release_sha), workspace_root: ex.workspaceRoot,
      canonical_fds: [{ fd: 3, path: heldRollout, device: heldRolloutStat.dev, inode: heldRolloutStat.ino, bytes: heldRolloutStat.size }] },
  ]
  const hScope = await makeCommandScopeFixture({
    ...live, inv: '88888888888888888888888888888888', mainPid: hMainPid, processes: hProcesses, beforeAt: hBeforeAt, afterAt: hAfterAt,
  })
  const heldRequest = {
    schema_version: 'workstation_control.rh_stopped_participant_recovery_request.v1', ...bound,
    runtime_dir: runtime, operation_id: randomUUID(), participant_index_sha256: heldInit.participantIndexSha256,
    anchor_execution_id: ex.executionId,
    original_pause: { operation_id: pauseId, revision: pause.state.revision, state_sha256: pause.stateSha256, operation_sha256: pause.operationSha256 },
    held_restart: {
      hold_release_sha: bound.release_sha,
      status: await seal(root, 'h-status.json', {
        result: {
          binding: bound, state: { pauses: pause.state.pauses, revision: pause.state.revision },
          host: { recovery: { status: 'ready' }, retained_readers: [],
            participants: { restriction_active: true, pending_direction_operations: [], executions: [{ executionId: ex.executionId }] } },
        },
      }),
      processes_before: await seal(root, 'h-before.json', hScope.before),
      processes_after: await seal(root, 'h-after.json', hScope.after),
      service_scope: await seal(root, 'h-scope.json', hScope.scope),
    },
    input_reconciliations: [], collection_reconciliations: [],
  }

  const inspected = await inspectStoppedParticipantRecovery(heldRequest)
  assert.equal(inspected.status, 'ready')
  const applied = await applyStoppedParticipantRecovery(heldRequest)
  assert.equal(applied.status, 'completed')
  assert.deepEqual(await readStoppedParticipantRecovery(heldRequest), applied)
  assert.deepEqual(await applyStoppedParticipantRecovery(heldRequest), applied)

  const retained = (await store.readStoppedRecoveryState()).state.executions[ex.executionId]!
  assert.equal(Object.values(retained.closedNativeCustodies).filter(c => c.lostSession).length, 3)
  const results = new ParticipantResultCustody(path.join(runtime, 'participant-results'))
  const operations = new ParticipantOperationCustody(path.join(runtime, 'participant-operations'), results)
  await validateParticipantRecoveryReferences(retained, operations, results)

  // Verify every calculation basis in the archived held_restart work evidence.
  const heldRef = retained.closedNativeCustodyRecovery![custody4]!.recovery
  const crash1Ref = retained.closedNativeCustodyRecovery![custody1]!.recovery
  const crash2Ref = retained.closedNativeCustodyRecovery![custody2]!.recovery
  const unloadedRef = retained.closedNativeCustodyRecovery![custody3]!.recovery
  const heldEvidence = await results.readComplete(heldRef.evidence.handle, binding(retained), heldRef.evidence.payloadSha256)
  const work = asObject(asObject((heldEvidence.originals as JsonObject[])[0]!).work)
  assert.equal(work.calculation_inventory_mode, 'direct_stopped_records')
  assert.deepEqual(work.prior, unloadedRef)
  const byId = new Map((work.calculations as JsonObject[]).map(f => [String(f.calculation_id), f]))
  assert.equal(byId.size, 7)
  assert.equal(byId.get('calc-stopped')?.basis, 'prior_settled_calculation')
  assert.equal(byId.get('calc-stopped')?.prior_state, 'stopped')
  assert.equal(byId.get('calc-hist')?.basis, 'prior_settled_calculation')
  assert.equal(byId.get('calc-hist')?.prior_state, 'historical_terminal')
  assert.equal(byId.get('calc-retired')?.basis, 'verified_material_retirement')
  assert.equal(byId.get('calc-retired')?.prior_state, 'historical_terminal')
  assert.equal(byId.get('calc-closed-failed')?.basis, 'prior_closed_failed_without_receipt')
  assert.equal(byId.get('calc-closed-failed')?.custody_id, custody0)
  assert.equal(byId.get('calc-earlier-lost')?.basis, 'original_lost_session')
  assert.equal(asObject(asObject(asObject(byId.get('calc-earlier-lost')!.result).settlement).workload).operationId, crash1Ref.operationId)
  assert.equal(byId.get('calc-unverified-not-launched')?.basis, 'original_lost_session')
  assert.equal(asObject(asObject(asObject(byId.get('calc-unverified-not-launched')!.result).settlement).workload).operationId, crash2Ref.operationId)
  assert.equal(asObject(asObject(asObject(byId.get('calc-unverified-not-launched')!.result).settlement).workload).outcome, 'not_launched_before_crash')
  assert.equal(byId.get('calc-completed-oversized-before-crash')?.basis, 'original_lost_session')
  assert.equal(asObject(byId.get('calc-completed-oversized-before-crash')!.result).state, 'physically_closed')
  assert.equal(asObject(byId.get('calc-completed-oversized-before-crash')!.result).disposition, 'completed')
  assert.equal(asObject(asObject(asObject(byId.get('calc-completed-oversized-before-crash')!.result).settlement).workload).operationId, crash2Ref.operationId)
  assert.equal(asObject(asObject(asObject(byId.get('calc-completed-oversized-before-crash')!.result).settlement).workload).outcome, 'completed_by_verified_receipt_before_crash')

  // Negative replay checks on direct_stopped_records validation.
  const expectReplayReject = async (mutateWork: (w: JsonObject) => void, pattern: RegExp) => {
    const mutated = structuredClone(heldEvidence)
    mutateWork(asObject(asObject((mutated.originals as JsonObject[])[0]!).work))
    const newBytes = Buffer.byteLength(JSON.stringify(mutated))
    const patchedRef = { ...heldRef, evidence: { ...heldRef.evidence, totalBytes: newBytes } }
    const patchedRetained: ParticipantExecutionRecord = {
      ...retained,
      closedNativeCustodyRecovery: { ...retained.closedNativeCustodyRecovery, [custody4]: { kind: 'external_containment_reconciled', recovery: patchedRef } },
    }
    const origOp = await operations.read(heldRef.operationId, binding(retained))
    const fakeOps = Object.assign(Object.create(Object.getPrototypeOf(operations)), operations, {
      async read(id: string, caller: ParticipantBinding) {
        if (id === heldRef.operationId) return { ...origOp, response: { ...asObject(origOp.response), recovery: patchedRef } }
        return operations.read(id, caller)
      },
    }) as ParticipantOperationCustody
    const fakeResults = Object.assign(Object.create(Object.getPrototypeOf(results)), results, {
      async readComplete(handle: string, caller: ParticipantBinding, digest: string) {
        if (handle === heldRef.evidence.handle) return mutated
        return results.readComplete(handle, caller, digest)
      },
    }) as ParticipantResultCustody
    await assert.rejects(validateParticipantRecoveryReferences(patchedRetained, fakeOps, fakeResults), pattern)
  }
  await expectReplayReject(w => { delete w.calculation_inventory_mode }, /calculation_inventory_changed/)
  await expectReplayReject(w => { const c = w.calculations as JsonObject[]; c.push(structuredClone(c[0]!)) }, /calculation_inventory_changed/)
  await expectReplayReject(w => {
    const f = (w.calculations as JsonObject[]).find(x => x.calculation_id === 'calc-stopped')!
    f.prior_state = 'pending'
  }, /calculation_material_changed/)
  await expectReplayReject(w => {
    const f = (w.calculations as JsonObject[]).find(x => x.calculation_id === 'calc-retired')!
    f.prior_disposition = 'completed'
  }, /calculation_material_changed/)
  await expectReplayReject(w => {
    const f = (w.calculations as JsonObject[]).find(x => x.calculation_id === 'calc-closed-failed')!
    f.custody_id = custody1 // points to a lostSession custody, not a non-lost custody
  }, /calculation_material_changed/)
  await expectReplayReject(w => {
    const f = (w.calculations as JsonObject[]).find(x => x.calculation_id === 'calc-earlier-lost')!
    asObject(asObject(asObject(f.result).settlement).workload).operationId = crash2Ref.operationId
  }, /calculation_material_changed/)
})

test('crashed_service accepts an active maintenance pause as lastNativeState.pause_operation_id alongside operator original_pause', rootLane, async t => {
  const root = await fs.promises.mkdtemp(path.join(os.tmpdir(), 'rh-crash-maint-pause-'))
  t.after(() => fs.promises.rm(root, { recursive: true, force: true }))
  const runtime = path.join(root, 'runtime')
  const donorRelease = '0000000000000000000000000000000000000000'
  const donorRoot = path.join(root, 'releases', donorRelease)
  const boundaryFile = path.join(donorRoot, 'systems/workstation_control/packages/codex-thread-core/dist/boundary.js')
  const hostFile = path.join(donorRoot, 'systems/workstation_control/services/rh-mission-host/dist/participant-host.js')
  await fs.promises.mkdir(path.dirname(boundaryFile), { recursive: true, mode: 0o755 })
  await fs.promises.mkdir(path.dirname(hostFile), { recursive: true, mode: 0o755 })
  await fs.promises.writeFile(boundaryFile, "throw new Error('complete historical custody requires the immediately preceding closed Session and its actual final cut')\n", { mode: 0o644 })
  await fs.promises.writeFile(hostFile, "this.boundaries.get(executionId)?.restoreClosedManagedCustody(threadId, Object.values(execution.closedNativeCustodies), null)\nconst content = await callbacks.onManagedParticipantIdentityMaterialized(identity)\n", { mode: 0o644 })

  const live = await readLiveCgroupIdentity()
  const bound = { mission_id: 'mission.example.bsd.fixture1', workspace_root: path.join(root, 'workspace'), release_sha: donorRelease }
  const observedAt = '2026-12-02T22:15:00.000Z', afterAt = '2026-12-02T22:15:10.000Z'
  const maintPauseId = 'feedface-b293-54b9-945a-b9a042712827'
  const ex = execution(root, randomUUID(), randomUUID(), randomUUID())
  ex.nativeHelpers = {}
  ex.failure = { outcome: 'unresolved', execution_id: ex.executionId, phase: 'suspending', site: 'recover_native_participant', error_class: 'Error',
    source_locations: [{ module: 'codex-thread-core/boundary', line: 1, column: 1 }, { module: 'participant-host', line: 1, column: 1 }, { module: 'participant-host', line: 2, column: 1 }] }
  ex.lastNativeState = {
    state: 'retained_execution', pause_operation_id: maintPauseId,
    participant: { executionId: ex.executionId, threadId: ex.nativeThreadId, mode: 'goal', freshness: 'fresh', lifecycle: 'parking', observedAt,
      threadStatus: { type: 'idle' }, latestTurn: { id: randomUUID(), status: 'completed' }, activeTurnId: null, pendingOwnerOperations: 0,
      uncertainInputs: [], readErrors: [], commands: [], commandCoverage: 'recovered_partial', internalHelpers: [], goalStatus: 'paused',
      control: { executionId: ex.executionId, custodyId: randomUUID(), helpersCoverage: 'current_family_incarnation', helperMembers: [], helperGeneration: 0,
        held: true, admittedToolCalls: [], unresolvedCodeModeExecutions: [], admittedTools: 0, activeInference: 0, activeOwnerOperations: 0,
        waitingInference: 0, blockedTools: 0, familyAdmittedTools: 0, familyActiveInference: 0, familyActiveOwnerOperations: 0, familyWaitingInference: 0, commandSequence: 0 } },
    calculations: { status: 'pending', command_coverage: 'recovered_partial', observed_at: observedAt,
      unregistered_pending_commands: [], unresolved_native_helpers: [], calculations: [] },
    nativeOutputs: { status: 'pending', execution_id: ex.executionId, receipts: [], pending: [{ reason: 'native_execution_read_not_current' }] },
  }

  const controlDir = path.join(runtime, 'participant-control')
  const forbidden = async (): Promise<never> => { throw new Error('staging recovery cannot run a worker') }
  const control = new ParticipantControl({ directory: controlDir, binding: bound, accountBinding: 'fixture', owners: {
    stop: async () => ({ state: 'pending', result: { participant_quiescence: null } }), prepareResume: forbidden, prepareRecoverySource: forbidden,
    reconcileOperation: forbidden, readCapacity: forbidden, readAllowance: forbidden } })
  t.after(() => control.close())
  await control.execute({ operation: 'pause', operation_id: maintPauseId, binding: bound, input: { reason: 'maintenance', detail: 'Live account switch maintenance hold' } })
  await control.execute({ operation: 'pause', operation_id: pauseId, binding: bound, input: { reason: 'operator', detail: 'Post-crash operator hold' } })
  const pause = await readStoppedParticipantControl(controlDir, bound, pauseId)

  const store = new ParticipantStateStore(path.join(runtime, 'participants.json'), bound.mission_id)
  await store.load()
  await store.update(state => { state.executions = { [ex.executionId]: ex } })
  await fs.promises.mkdir(path.join(runtime, 'participant-communications'), { mode: 0o700 })
  await new ParticipantDirectionCustody(path.join(runtime, 'participant-directions'), bound.mission_id).pending()

  const initial = await store.readStoppedRecoveryState()
  const maintInv = '99ff862218ac4335a0f2649c637fceaf'
  const manifest = await writeCrashMaintenanceFixture(runtime, bound, { boot_id: live.liveBootUuid, maintenance_invocation: maintInv },
    [{ epoch_id: ex.executionId, thread_id: ex.nativeThreadId! }])
  const request = {
    schema_version: 'workstation_control.rh_stopped_participant_recovery_request.v1' as const, ...bound,
    runtime_dir: runtime, operation_id: randomUUID(), participant_index_sha256: initial.participantIndexSha256,
    anchor_execution_id: ex.executionId,
    original_pause: { operation_id: pauseId, revision: pause.state.revision, state_sha256: pause.stateSha256, operation_sha256: pause.operationSha256 },
    crashed_service: {
      ...manifest, source_release_root: donorRoot,
      physical_scope: await seal(root, 'maint-pause-scope.json', makeCrashScopeSource({
        ...live, donorRelease, originalInv: '01e0ed85442e478ab7435a9a1674ddca', maintInv, observedAt, afterAt,
      })),
      calculation_custody: await seal(root, 'maint-pause-calcs.json', {
        schema_version: 'workstation_control.rh_stopped_calculation_evidence.v1', mission_id: bound.mission_id, release_sha: bound.release_sha, checks: [],
      }),
    },
    input_reconciliations: [], collection_reconciliations: [],
  }

  const inspected = await inspectStoppedParticipantRecovery(request)
  assert.equal(inspected.status, 'ready')
  const applied = await applyStoppedParticipantRecovery(request)
  assert.equal(applied.status, 'completed')
  assert.deepEqual(await readStoppedParticipantRecovery(request), applied)
  assert.deepEqual(await applyStoppedParticipantRecovery(request), applied)

  const retained = (await store.readStoppedRecoveryState()).state.executions[ex.executionId]!
  const results = new ParticipantResultCustody(path.join(runtime, 'participant-results'))
  const operations = new ParticipantOperationCustody(path.join(runtime, 'participant-operations'), results)
  await validateParticipantRecoveryReferences(retained, operations, results)

  // Verify the recorded proof kept the exact active maintenance pause ID.
  const recRef = retained.closedNativeCustodyRecovery![ex.nativeCustodyId!]!.recovery
  const evData = await results.readComplete(recRef.evidence.handle, binding(retained), recRef.evidence.payloadSha256)
  const original = asObject((evData.originals as JsonObject[])[0]!)
  assert.equal(asObject(original.proof).original_pause_id, maintPauseId)
  assert.ok((original.quota_ids as string[]).includes(maintPauseId))
  assert.ok((original.quota_ids as string[]).includes(pauseId))
})

test('crashed_service accepts a dormant closed suspended peer without a maintenance observation row and rejects non-dormant or open suspended peers', rootLane, async t => {
  const root = await fs.promises.mkdtemp(path.join(os.tmpdir(), 'rh-crash-dormant-suspended-'))
  t.after(() => fs.promises.rm(root, { recursive: true, force: true }))
  const runtime = path.join(root, 'runtime')
  const donorRelease = '0000000000000000000000000000000000000000'
  const donorRoot = path.join(root, 'releases', donorRelease)
  const boundaryFile = path.join(donorRoot, 'systems/workstation_control/packages/codex-thread-core/dist/boundary.js')
  const hostFile = path.join(donorRoot, 'systems/workstation_control/services/rh-mission-host/dist/participant-host.js')
  await fs.promises.mkdir(path.dirname(boundaryFile), { recursive: true, mode: 0o755 })
  await fs.promises.mkdir(path.dirname(hostFile), { recursive: true, mode: 0o755 })
  await fs.promises.writeFile(boundaryFile, "throw new Error('complete historical custody requires the immediately preceding closed Session and its actual final cut')\n", { mode: 0o644 })
  await fs.promises.writeFile(hostFile, "this.boundaries.get(executionId)?.restoreClosedManagedCustody(threadId, Object.values(execution.closedNativeCustodies), null)\nconst content = await callbacks.onManagedParticipantIdentityMaterialized(identity)\n", { mode: 0o644 })

  const live = await readLiveCgroupIdentity()
  const bound = { mission_id: 'mission.example.bsd.fixture1', workspace_root: path.join(root, 'workspace'), release_sha: donorRelease }
  const observedAt = '2026-12-02T22:15:00.000Z', afterAt = '2026-12-02T22:15:10.000Z'

  const active = execution(root, randomUUID(), randomUUID(), randomUUID())
  active.nativeHelpers = {}
  active.failure = { outcome: 'unresolved', execution_id: active.executionId, phase: 'suspending', site: 'recover_native_participant', error_class: 'Error',
    source_locations: [{ module: 'codex-thread-core/boundary', line: 1, column: 1 }, { module: 'participant-host', line: 1, column: 1 }, { module: 'participant-host', line: 2, column: 1 }] }
  active.lastNativeState = {
    state: 'retained_execution', pause_operation_id: pauseId,
    participant: { executionId: active.executionId, threadId: active.nativeThreadId, mode: 'goal', freshness: 'fresh', lifecycle: 'parking', observedAt,
      threadStatus: { type: 'idle' }, latestTurn: { id: randomUUID(), status: 'completed' }, activeTurnId: null, pendingOwnerOperations: 0,
      uncertainInputs: [], readErrors: [], commands: [], commandCoverage: 'recovered_partial', internalHelpers: [], goalStatus: 'paused',
      control: { executionId: active.executionId, custodyId: randomUUID(), helpersCoverage: 'current_family_incarnation', helperMembers: [], helperGeneration: 0,
        held: true, admittedToolCalls: [], unresolvedCodeModeExecutions: [], admittedTools: 0, activeInference: 0, activeOwnerOperations: 0,
        waitingInference: 0, blockedTools: 0, familyAdmittedTools: 0, familyActiveInference: 0, familyActiveOwnerOperations: 0, familyWaitingInference: 0, commandSequence: 0 } },
    calculations: { status: 'pending', command_coverage: 'recovered_partial', observed_at: observedAt,
      unregistered_pending_commands: [], unresolved_native_helpers: [], calculations: [] },
    nativeOutputs: { status: 'pending', execution_id: active.executionId, receipts: [], pending: [{ reason: 'native_execution_read_not_current' }] },
  }

  const helperThread = randomUUID(), helperCustody = randomUUID()
  const dormant = execution(root, randomUUID(), randomUUID(), randomUUID())
  dormant.phase = 'suspended'
  dormant.disposition = 'suspend'
  dormant.nativeHelpers = {
    [helperThread]: {
      nativeThreadId: helperThread, parentThreadId: dormant.nativeThreadId!, nativeCustodyId: helperCustody,
      nativeCodeModeCollections: {}, closedNativeCustodies: {},
    },
  }
  const dormantRootClosed: ParticipantClosedNativeCustody = {
    executionId: dormant.executionId, nativeThreadId: dormant.nativeThreadId!, custodyId: dormant.nativeCustodyId!,
    closedAt: '2026-12-01T10:00:00.000Z', finalCommandSequence: 0, commands: [],
  }
  const dormantHelperClosed: ParticipantClosedNativeCustody = {
    executionId: dormant.executionId, nativeThreadId: helperThread, custodyId: helperCustody,
    closedAt: '2026-12-01T10:00:00.000Z', finalCommandSequence: 0, commands: [],
  }
  const collectionKey = hash(JSON.stringify([dormant.nativeCustodyId!, 'turn-1', 'call-1', 'cell-1']))

  const controlDir = path.join(runtime, 'participant-control')
  const forbidden = async (): Promise<never> => { throw new Error('staging recovery cannot run a worker') }
  const control = new ParticipantControl({ directory: controlDir, binding: bound, accountBinding: 'fixture', owners: {
    stop: async () => ({ state: 'pending', result: { participant_quiescence: null } }), prepareResume: forbidden, prepareRecoverySource: forbidden,
    reconcileOperation: forbidden, readCapacity: forbidden, readAllowance: forbidden } })
  t.after(() => control.close())
  await control.execute({ operation: 'pause', operation_id: pauseId, binding: bound, input: { reason: 'operator', detail: 'Post-crash operator hold' } })
  const pause = await readStoppedParticipantControl(controlDir, bound, pauseId)

  const store = new ParticipantStateStore(path.join(runtime, 'participants.json'), bound.mission_id)
  await store.load()
  await store.update(state => { state.executions = { [active.executionId]: active, [dormant.executionId]: dormant } })
  await fs.promises.mkdir(path.join(runtime, 'participant-communications'), { mode: 0o700 })
  await new ParticipantDirectionCustody(path.join(runtime, 'participant-directions'), bound.mission_id).pending()

  const maintInv = '88ee751107fb322490e1538b526ebd9e'
  const manifest = await writeCrashMaintenanceFixture(runtime, bound, { boot_id: live.liveBootUuid, maintenance_invocation: maintInv },
    [{ epoch_id: active.executionId, thread_id: active.nativeThreadId! }])
  const crash = {
    ...manifest, source_release_root: donorRoot,
    physical_scope: await seal(root, 'dormant-peer-scope.json', makeCrashScopeSource({
      ...live, donorRelease, originalInv: '12d1de74331d3679a63249890563ccbb', maintInv, observedAt, afterAt,
    })),
    calculation_custody: await seal(root, 'dormant-peer-calcs.json', {
      schema_version: 'workstation_control.rh_stopped_calculation_evidence.v1', mission_id: bound.mission_id, release_sha: bound.release_sha, checks: [],
    }),
  }
  const makeRequest = (participantIndexSha256: string) => ({
    schema_version: 'workstation_control.rh_stopped_participant_recovery_request.v1' as const, ...bound,
    runtime_dir: runtime, operation_id: randomUUID(), participant_index_sha256: participantIndexSha256,
    anchor_execution_id: active.executionId,
    original_pause: { operation_id: pauseId, revision: pause.state.revision, state_sha256: pause.stateSha256, operation_sha256: pause.operationSha256 },
    crashed_service: crash, input_reconciliations: [], collection_reconciliations: [],
  })

  // Open root custody on absent-observation suspended peer is rejected.
  const openRoot = await store.readStoppedRecoveryState()
  await assert.rejects(inspectStoppedParticipantRecovery(makeRequest(openRoot.participantIndexSha256)),
    /stopped_recovery_terminal_original_not_closed/)

  // Closed root custody with open helper custody is still rejected.
  await store.update(state => {
    const peer = structuredClone(state.executions[dormant.executionId]!)
    peer.closedNativeCustodies[dormant.nativeCustodyId!] = dormantRootClosed
    state.executions[dormant.executionId] = peer
  })
  const openHelper = await store.readStoppedRecoveryState()
  await assert.rejects(inspectStoppedParticipantRecovery(makeRequest(openHelper.participantIndexSha256)),
    /stopped_recovery_terminal_original_not_closed/)

  // Closed root and helper custody with an unsettled code-mode collection is still rejected.
  await store.update(state => {
    const peer = structuredClone(state.executions[dormant.executionId]!)
    peer.nativeHelpers![helperThread]!.closedNativeCustodies[helperCustody] = dormantHelperClosed
    peer.nativeCodeModeCollections[collectionKey] = {
      custodyId: dormant.nativeCustodyId!, turnId: 'turn-1', callId: 'call-1', cellId: 'cell-1',
      ordinal: 0, pendingOperationId: 'op-1', lastRetainedOperationId: null, collected: false,
    }
    state.executions[dormant.executionId] = peer
  })
  const unsettledCollection = await store.readStoppedRecoveryState()
  await assert.rejects(inspectStoppedParticipantRecovery(makeRequest(unsettledCollection.participantIndexSha256)),
    /stopped_recovery_terminal_original_not_closed/)

  // Fully closed and settled suspended peer with disposition='continue' is rejected as unaccounted.
  await store.update(state => {
    const peer = structuredClone(state.executions[dormant.executionId]!)
    peer.nativeCodeModeCollections[collectionKey] = {
      ...peer.nativeCodeModeCollections[collectionKey]!, pendingOperationId: null, collected: true,
    }
    peer.disposition = 'continue'
    state.executions[dormant.executionId] = peer
  })
  const continuingSuspended = await store.readStoppedRecoveryState()
  await assert.rejects(inspectStoppedParticipantRecovery(makeRequest(continuingSuspended.participantIndexSha256)),
    /stopped_recovery_crash_unaccounted_execution/)

  // Dormant closed suspended peer (disposition='suspend') is admitted and left untouched through inspect, apply, and read.
  await store.update(state => {
    const peer = structuredClone(state.executions[dormant.executionId]!)
    peer.disposition = 'suspend'
    state.executions[dormant.executionId] = peer
  })
  const initial = await store.readStoppedRecoveryState()
  const dormantBefore = structuredClone(initial.state.executions[dormant.executionId]!)
  const request = makeRequest(initial.participantIndexSha256)

  const inspected = await inspectStoppedParticipantRecovery(request)
  assert.equal(inspected.status, 'ready')
  assert.deepEqual(inspected.execution_ids, [active.executionId, dormant.executionId].sort())
  assert.deepEqual(inspected.recovered_execution_ids, [active.executionId])

  const applied = await applyStoppedParticipantRecovery(request)
  assert.equal(applied.status, 'completed')
  assert.deepEqual(asObject(applied.receipt).execution_ids, [active.executionId, dormant.executionId].sort())
  assert.deepEqual(asObject(applied.receipt).recovered_execution_ids, [active.executionId])
  assert.deepEqual(await readStoppedParticipantRecovery(request), applied)
  assert.deepEqual(await applyStoppedParticipantRecovery(request), applied)

  const retained = (await store.readStoppedRecoveryState()).state.executions
  assert.deepEqual(retained[dormant.executionId], dormantBefore)
  assert.equal(retained[active.executionId]!.closedNativeCustodies[active.nativeCustodyId!]!.finalCommandSequence, null)
  const results = new ParticipantResultCustody(path.join(runtime, 'participant-results'))
  const operations = new ParticipantOperationCustody(path.join(runtime, 'participant-operations'), results)
  await validateParticipantRecoveryReferences(retained[active.executionId]!, operations, results)
  await validateParticipantRecoveryReferences(retained[dormant.executionId]!, operations, results)
})

test('verifyStoppedClosedCustody accepts cleanly closed cohort with empty pauses and rejects open custody or present quiescence', async context => {
  const dir = await fs.promises.mkdtemp(path.join(os.tmpdir(), 'vm-closed-custody-'))
  context.after(() => fs.promises.rm(dir, { recursive: true, force: true }))
  const runtimeDir = path.join(dir, 'runtime'), workspaceRoot = path.join(dir, 'workspace'), selectedRoot = path.join(dir, 'release')
  await fs.promises.mkdir(path.join(runtimeDir, 'participant-control'), { recursive: true, mode: 0o700 })
  await fs.promises.mkdir(workspaceRoot, { recursive: true, mode: 0o700 })
  await fs.promises.mkdir(selectedRoot, { recursive: true, mode: 0o700 })
  const missionId = 'mission.bsd.closed.fixture', execId = 'exec-closed-1', threadId = 'thread-closed-1', custodyId = 'custody-closed-1'
  const store = new ParticipantStateStore(path.join(runtimeDir, 'participants.json'), missionId)
  await store.load()
  const base = execution(dir, execId, threadId, custodyId)
  const closedExec: ParticipantExecutionRecord = {
    ...base, phase: 'suspended',
    closedNativeCustodies: {
      [custodyId]: {
        executionId: execId, nativeThreadId: threadId, custodyId,
        finalCommandSequence: 0, commands: [], closedAt: '2026-12-03T06:11:53.000Z',
      },
    },
  }
  await store.update(state => { state.executions = { [execId]: closedExec } })
  await store.drain()
  const controlState = { schema_version: 1, mission_id: missionId, workspace_root: workspaceRoot, revision: 10, pauses: [] }
  await fs.promises.writeFile(path.join(runtimeDir, 'participant-control', 'state.json'), JSON.stringify(controlState), { mode: 0o600 })
  const stopped = await store.readStoppedRecoveryState()
  const request = {
    schema_version: 'workstation_control.rh_stopped_closed_custody_check.v1',
    mission_id: missionId, release_sha: release, workspace_root: workspaceRoot,
    runtime_dir: runtimeDir, participant_index_sha256: stopped.participantIndexSha256,
    selected_repo_root: selectedRoot,
  }
  const verified = await verifyStoppedClosedCustody(request)
  assert.equal(verified.status, 'closed_custody_verified')
  assert.equal(verified.execution_count, 1)
  assert.equal(verified.pause_count, 0)
  assert.equal(verified.participant_quiescence, null)
  // Must refuse to bypass a present participant-quiescence.json.
  const proofPath = path.join(runtimeDir, 'participant-quiescence.json')
  await fs.promises.writeFile(proofPath, '{"status":"invalid"}', { mode: 0o600 })
  await assert.rejects(() => verifyStoppedClosedCustody(request), /stopped_recovery_quiescence_present/)
  await fs.promises.unlink(proofPath)
  // Must reject non-quiescent phase or open custody.
  await store.update(state => { state.executions[execId]!.phase = 'running' })
  await store.drain()
  const runningState = await store.readStoppedRecoveryState()
  await assert.rejects(() => verifyStoppedClosedCustody({ ...request, participant_index_sha256: runningState.participantIndexSha256 }),
    /stopped_recovery_execution_not_quiescent/)
  await store.update(state => {
    state.executions[execId]!.phase = 'suspended'
    state.executions[execId]!.nativeCustodyId = 'custody-open-2'
  })
  await store.drain()
  const openState = await store.readStoppedRecoveryState()
  await assert.rejects(() => verifyStoppedClosedCustody({ ...request, participant_index_sha256: openState.participantIndexSha256 }),
    /stopped_recovery_open_native_custody/)
})

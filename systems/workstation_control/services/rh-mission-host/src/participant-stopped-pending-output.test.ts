import assert from 'node:assert/strict'
import { execFileSync, spawnSync } from 'node:child_process'
import { createHash, randomUUID } from 'node:crypto'
import { constants, promises as fs } from 'node:fs'
import os from 'node:os'
import path from 'node:path'
import test from 'node:test'
import { setTimeout as delay } from 'node:timers/promises'
import { fileURLToPath } from 'node:url'
import { gunzipSync } from 'node:zlib'
import type { ManagedParticipantCommandOutcome } from '../../../packages/codex-thread-core/dist/index.js'
import { missionPermissionProfileId, RELEASE_CODEX_CLI_RELATIVE_PATH } from './config.js'
import type { JsonObject, ParticipantBinding } from './mission-bridge.js'
import { ParticipantCalculations, calculationPlanDigest, type CalculationOwners, type CalculationPlan } from './participant-calculations.js'
import { participantDigest } from './participant-communications.js'
import { ParticipantControl, readStoppedParticipantControl } from './participant-control.js'
import { ParticipantDirectionCustody } from './participant-directions.js'
import { normalizePendingOutputRevision } from './participant-maintenance-preflight.js'
import { ParticipantOperationCustody, ParticipantResultCustody } from './participant-results.js'
import { ParticipantStateStore, participantRequestBindingMetadata, type ParticipantExecutionRecord } from './participant-state.js'
import { applyStoppedParticipantRecovery, inspectStoppedParticipantRecovery, readStoppedParticipantRecovery,
  validateParticipantRecoveryReferences, verifyMaintenanceFamilyBefore,
  type MaintenanceObligations, type StoppedParticipantRecoveryRequest } from './participant-stopped-recovery.js'
import { parsePendingOutputCells, readPendingOutputTail, verifyPendingOutputTail, type PendingOutputCell } from './participant-stopped-pending-output.js'

const digest = (data: string) => createHash('sha256').update(data).digest('hex')
const turn = 'turn', call = 'call', thread = 'thread', executionId = 'exec', custody = 'custody'
const response = (type: string, call_id: string, rest: object = {}) => JSON.stringify({type:'response_item',
  payload:{type,call_id,internal_chat_message_metadata_passthrough:{turn_id:turn},...rest}})+'\n'
const running = 'Script running with cell ID 5\nWall time 0.1 seconds\nOutput:\n'
async function fixture(dir: string, {terminal = false, beforeYield = '', afterYield = '', primary}: {
  terminal?: boolean; beforeYield?: string; afterYield?: string; primary?: string
} = {}) {
  const file = path.join(dir,'rollout-x-thread.jsonl'), prefix = '{}\n'
  const origin = response('custom_tool_call',call,{name:'exec',input:'await originalOperation()'})
  const lower = JSON.stringify({type:'event_msg',payload:{type:'item_completed',thread_id:thread,turn_id:turn,
    item:{type:'DynamicToolCall',status:'completed',success:false,content_items:[{type:'inputText',text:'original failure'}]}}})+'\n'
  const yielded = primary ?? response('custom_tool_call_output',call,{id:'initial',output:running})
  const wait = (id: string) => response('function_call',id,{name:'wait',arguments:'{"cell_id":"5"}'})
  const tail = origin+lower+beforeYield+yielded+afterYield+wait('wait1')+response('function_call_output','wait1',{
    output:[{type:'input_text',text:terminal ? 'Script completed\nOutput:\n' : running}]})+wait('wait2')
  await fs.writeFile(file,prefix+tail)
  const stat = await fs.stat(file), offset = Buffer.byteLength(prefix)
  const range = (text: string, start: number) => ({path:file,start_byte:start,end_byte:start+Buffer.byteLength(text),sha256:digest(text)})
  const cell: PendingOutputCell = {execution_id:executionId,native_thread_id:thread,custody_id:custody,turn_id:turn,call_id:call,cell_id:'5',
    canonical_call:range(origin,offset),canonical_yield:range(yielded,offset+Buffer.byteLength(origin+lower+beforeYield)),canonical_tail:range(tail,offset)}
  const execution = {executionId,nativeThreadId:thread,nativeCustodyId:custody,workspaceRoot:dir} as ParticipantExecutionRecord
  const before = {processes:[{workspace_root:dir,canonical_fds:[{path:file,bytes:cell.canonical_yield.end_byte,device:stat.dev,inode:stat.ino}]}]}
  return {cell,execution,before,tail,file}
}

test('preserves exact lower-layer failure, original yield and outstanding wait under their own identities',async t=>{
  const dir=await fs.mkdtemp(path.join(os.tmpdir(),'rh-pending-output-')); t.after(()=>fs.rm(dir,{recursive:true,force:true}))
  const {cell,execution,before,tail,file}=await fixture(dir)
  assert.deepEqual(parsePendingOutputCells([cell],executionId),[cell])
  const bytes=await readPendingOutputTail(cell,execution,before)
  assert.equal(gunzipSync(Buffer.from(bytes,'base64')).toString(),tail)
  const proof=verifyPendingOutputTail(cell,execution,before,bytes)
  assert.equal(proof.native_terminal_result,null)
  assert.equal(proof.execution_outcome,'unknown_after_last_yield')
  assert.deepEqual((proof.waits as Array<{response_sha256:string|null}>).map(w=>Boolean(w.response_sha256)),[true,false])
  await fs.appendFile(file,'{}\n')
  await assert.rejects(readPendingOutputTail(cell,execution,before),/inode_or_eof_changed/)
  assert.deepEqual(verifyPendingOutputTail(cell,execution,before,bytes),proof)
})

test('rejects a native terminal, incomplete original, conflicting reader or unowned file',async t=>{
  const dir=await fs.mkdtemp(path.join(os.tmpdir(),'rh-pending-output-')); t.after(()=>fs.rm(dir,{recursive:true,force:true}))
  const {cell,execution,before}=await fixture(dir,{terminal:true}), bytes=await readPendingOutputTail(cell,execution,before)
  assert.throws(()=>verifyPendingOutputTail(cell,execution,before,bytes),/wait_not_yielded/)
  assert.throws(()=>verifyPendingOutputTail({...cell,turn_id:'wrong'},execution,before,bytes),/original_changed/)
  assert.throws(()=>parsePendingOutputCells([cell,cell],executionId),/inventory_invalid/)
  assert.throws(()=>parsePendingOutputCells([{...cell,canonical_tail:{...cell.canonical_tail,start_byte:0}}],executionId),/range_order_invalid/)
  await assert.rejects(readPendingOutputTail({...cell,custody_id:'wrong'},execution,before),/owner_changed/)
  await assert.rejects(readPendingOutputTail({...cell,canonical_tail:{...cell.canonical_tail,sha256:'0'.repeat(64)}},execution,before),/tail_digest_changed/)
})

const notification = (id: string, output: unknown, more: object = {}) =>
  response('custom_tool_call_output',call,{id,name:'exec',output,...more})

test('retains native exec notifications as text while the original reader is still yielding',async t=>{
  const dir = await fs.mkdtemp(path.join(os.tmpdir(),'rh-pending-output-'))
  t.after(()=>fs.rm(dir,{recursive:true,force:true}))
  const {cell,execution,before,tail} = await fixture(dir,{
    beforeYield:notification('notice1','  194/872  '),
    afterYield:notification('notice2','1 active')+notification('notice3','Script completed\nOutput:\n')
  })
  const bytes = await readPendingOutputTail(cell,execution,before)
  assert.equal(gunzipSync(Buffer.from(bytes,'base64')).toString(),tail)
  const proof = verifyPendingOutputTail(cell,execution,before,bytes)
  assert.equal(proof.execution_outcome,'unknown_after_last_yield')
  assert.equal(proof.native_terminal_result,null)
})

test('rejects misbound or malformed progress and still requires the exact original native yield',async t=>{
  const dir = await fs.mkdtemp(path.join(os.tmpdir(),'rh-pending-output-'))
  t.after(()=>fs.rm(dir,{recursive:true,force:true}))
  const note = notification('notice','1 active')
  const cases: [Parameters<typeof fixture>[1], RegExp][] = [
    [{afterYield:notification('notice','1 active',{internal_chat_message_metadata_passthrough:{turn_id:'other'}})}, /notification_invalid/],
    [{afterYield:notification('','1 active')}, /notification_invalid/],
    [{afterYield:notification('notice','  ')}, /notification_invalid/],
    [{afterYield:notification('notice',[{type:'input_text',text:running}])}, /notification_invalid/],
    [{afterYield:note+note}, /notification_invalid/],
    [{afterYield:notification('initial','1 active')}, /notification_invalid/],
    [{beforeYield:notification('initial','1 active')}, /yield_changed/],
    [{primary:notification('notice',running)}, /wait_changed/],
    [{primary:response('custom_tool_call_output',call,{name:'other',output:running})}, /yield_changed/],
    [{afterYield:response('custom_tool_call_output',call,{output:'Script completed\nOutput:\n'})}, /original_changed/],
    [{afterYield:note,terminal:true}, /wait_not_yielded/]
  ]
  for (const [options,error] of cases) {
    const {cell,execution,before} = await fixture(dir,options)
    const bytes = await readPendingOutputTail(cell,execution,before)
    assert.throws(()=>verifyPendingOutputTail(cell,execution,before,bytes),error)
  }
})

const rootStagingLane = {
  skip: process.platform !== 'linux' || process.geteuid?.() !== 0 || os.hostname() !== 'staging.example.invalid'
    ? 'Requires isolated root systemd staging host (staging.example.invalid).' : false,
}

async function combinedMaterial(root: string, runtimeDir: string, observedAt: string) {
  const missionId = 'mission.example.bsd.fixture1'
  const releaseSha = 'a'.repeat(40)
  const storeRoot = path.join(root, 'science')
  const execId = 'feedface-3f7d-4dce-a790-c3e8330e11c6'
  const participantId = 'participant-' + execId
  const rootThread = 'feedface-05c8-7e3c-b793-edde515b37cb'
  const rootCustody = 'root-custody-' + execId
  const helperThread = 'feedface-61a3-7ed9-b52d-c37724fbc161'
  const helperCustody = 'helper-custody-' + helperThread
  const workspaceRoot = path.join(root, 'workspaces', execId)
  await fs.mkdir(workspaceRoot, { recursive: true, mode: 0o755 })
  await fs.mkdir(storeRoot, { recursive: true, mode: 0o755 })
  await fs.mkdir(runtimeDir, { recursive: true, mode: 0o755 })
  await fs.mkdir(path.join(runtimeDir, 'participant-calculations'), { recursive: true, mode: 0o700 })

  const rootTurn = 'root-quota-turn', rootCall = 'call-cell-86', cellId = '86'
  const colKey = digest(JSON.stringify([rootCustody, rootTurn, rootCall, cellId]))
  const opId = (ordinal: number) => digest(`${execId}\0host-code-mode:${colKey}:${ordinal}`)
  const results = new ParticipantResultCustody(path.join(runtimeDir, 'participant-results'))
  const operations = new ParticipantOperationCustody(path.join(runtimeDir, 'participant-operations'), results)
  const caller: ParticipantBinding = { participantId, executionId: execId, nativeThreadId: rootThread }
  const poll0 = opId(0)
  const pollReq = (id: string) => ({
    tool: 'host_code_mode_collection',
    source: { kind: 'host_native_execution_observation', execution_id: execId, native_thread_id: rootThread, custody_id: rootCustody },
    operation: { operationId: id, action: 'poll', custodyId: rootCustody, turnId: rootTurn, callId: rootCall, cellId },
  })
  const pollResp = (id: string) => ({
    executionId: execId, custodyId: rootCustody, operationId: id, state: 'completed', reason: null,
    result: {
      source: 'live', terminal: false, acknowledged: true, turnId: rootTurn, callId: rootCall, cellId,
      runtimeResponse: { Yielded: { cell_id: cellId, content_items: [{ type: 'input_text', text: 'working' }] } },
    },
  })
  await operations.begin(poll0, caller, pollReq(poll0))
  await operations.complete(poll0, caller, pollReq(poll0), pollResp(poll0))

  const rootRollout = path.join(root, `rollout-2026-12-01T00-00-00-${rootThread}.jsonl`)
  const prefix = JSON.stringify({ type: 'session_meta', payload: { id: rootThread } }) + '\n'
  const callLine = JSON.stringify({
    type: 'response_item',
    payload: { type: 'custom_tool_call', call_id: rootCall, name: 'exec', input: 'await compute()',
      internal_chat_message_metadata_passthrough: { turn_id: rootTurn } },
  }) + '\n'
  const yieldLine = JSON.stringify({
    type: 'response_item',
    payload: { type: 'custom_tool_call_output', call_id: rootCall, id: 'yield-86',
      output: `Script running with cell ID ${cellId}\nWall time 1.2 seconds\nOutput:\n`,
      internal_chat_message_metadata_passthrough: { turn_id: rootTurn } },
  }) + '\n'
  const tail = callLine + yieldLine
  await fs.writeFile(rootRollout, prefix + tail, { mode: 0o644 })
  const rootStat = await fs.stat(rootRollout)
  const rootOffset = Buffer.byteLength(prefix)
  const mkRange = (filePath: string, text: string, start: number) => ({
    path: filePath, start_byte: start, end_byte: start + Buffer.byteLength(text), sha256: digest(text),
  })
  const cell: PendingOutputCell = {
    execution_id: execId, native_thread_id: rootThread, custody_id: rootCustody,
    turn_id: rootTurn, call_id: rootCall, cell_id: cellId,
    canonical_call: mkRange(rootRollout, callLine, rootOffset),
    canonical_yield: mkRange(rootRollout, yieldLine, rootOffset + Buffer.byteLength(callLine)),
    canonical_tail: mkRange(rootRollout, tail, rootOffset),
  }

  const helperTurn = 'helper-clean-turn', helperItem = 'exec-2efef24a', helperProcId = '62613'
  const helperRollout = path.join(root, `rollout-2026-12-01T00-00-01-${helperThread}.jsonl`)
  const helperEventLine = JSON.stringify({
    type: 'event_msg',
    payload: {
      type: 'item_completed', thread_id: helperThread, turn_id: helperTurn,
      started_at_ms: Date.parse(observedAt) - 5000, completed_at_ms: Date.parse(observedAt) - 2000,
      item: {
        type: 'CommandExecution', id: helperItem, process_id: helperProcId,
        cwd: workspaceRoot, command: ['/bin/sh', '-c', 'curl blocked'], source: 'unified_exec_startup',
        status: 'failed', exit_code: -1, duration: { secs: 3, nanos: 12000000 },
        aggregated_output: 'network access denied',
      },
    },
  }) + '\n'
  await fs.writeFile(helperRollout, helperEventLine, { mode: 0o644 })
  const helperStat = await fs.stat(helperRollout)
  const containedHelper = {
    execution_id: execId, native_thread_id: helperThread, custody_id: helperCustody,
    turn_id: helperTurn, item_id: helperItem, process_id: helperProcId,
    canonical_item: { path: helperRollout, start_byte: 0, end_byte: Buffer.byteLength(helperEventLine), sha256: digest(helperEventLine) },
  }

  const managedFailed = { itemId: helperItem, turnId: helperTurn, processId: helperProcId, status: 'failed' as const, exitCode: 137, descendantStatus: 'unestablished' as const }
  const helperMembers = [{ threadId: helperThread, parentThreadId: rootThread, custodyId: helperCustody, closed: false }]
  const groupControl = {
    helpersCoverage: 'current_family_incarnation', helperGeneration: 2, helperMembers,
    familyAdmittedTools: 0, familyActiveInference: 0, familyWaitingInference: 0, familyActiveOwnerOperations: 0,
  }
  const quotaId = 'quota-' + randomUUID()
  const nativeHelper = {
    executionId: execId, threadId: helperThread, mode: 'turn', observedAt, freshness: 'fresh', lifecycle: 'parking',
    goalStatus: null, activeTurnId: null, threadStatus: { type: 'idle' }, latestTurn: { id: helperTurn, status: 'completed' },
    pendingOwnerOperations: 0, uncertainInputs: [], readErrors: [], commandCoverage: 'connection_lifetime',
    commands: [managedFailed], internalHelpers: [], internalHelperParentThreadId: rootThread,
    control: {
      executionId: execId, custodyId: helperCustody, held: true, ...groupControl,
      admittedTools: 0, blockedTools: 0, waitingInference: 0, activeInference: 0, activeOwnerOperations: 0,
      admittedToolCalls: [], unresolvedCodeModeExecutions: [], commandSequence: 1,
    },
  }
  const nativeRoot = {
    executionId: execId, threadId: rootThread, mode: 'goal', observedAt, freshness: 'fresh', lifecycle: 'parking',
    goalStatus: 'usageLimited', activeTurnId: null, threadStatus: { type: 'systemError' },
    latestTurn: { id: rootTurn, status: 'failed', quotaFailure: true },
    pendingOwnerOperations: 0, uncertainInputs: [], readErrors: [], commandCoverage: 'connection_lifetime',
    commands: [], internalHelpers: [nativeHelper],
    control: {
      executionId: execId, custodyId: rootCustody, held: true, ...groupControl,
      admittedTools: 0, blockedTools: 1, waitingInference: 0, activeInference: 0, activeOwnerOperations: 0,
      admittedToolCalls: [], unresolvedCodeModeExecutions: [{ turnId: rootTurn, callId: rootCall, cellId }], commandSequence: 0,
    },
  }
  const lastNativeState = {
    state: 'retained_execution', pause_operation_id: quotaId, participant: nativeRoot,
    calculations: {
      observed_at: observedAt, command_coverage: 'connection_lifetime', status: 'pending',
      calculations: [], unresolved_native_helpers: [],
      unregistered_pending_commands: [{ nativeThreadId: helperThread, ...managedFailed }],
    },
    nativeOutputs: {
      execution_id: execId, status: 'pending', receipts: [],
      pending: [{ collection_key: colKey, operation_id: poll0, reason: 'native_cell_continues_after_retained_output' }],
    },
  }
  const execution: ParticipantExecutionRecord = {
    participantId, executionId: execId, nativeThreadId: rootThread, nativeCustodyId: rootCustody,
    workspaceRoot, role: 'role1', phase: 'suspending', launchId: 'launch-' + execId, dispatchId: 'dispatch-' + execId,
    originalOperationId: 'orig-' + execId, disposition: 'continue', assignmentId: null, responsibilityId: missionId + '.role1',
    nativeHelpers: {
      [helperThread]: {
        nativeThreadId: helperThread, parentThreadId: rootThread, nativeCustodyId: helperCustody,
        nativeCodeModeCollections: {}, closedNativeCustodies: {},
      },
    },
    nativeCodeModeCollections: {
      [colKey]: {
        custodyId: rootCustody, turnId: rootTurn, callId: rootCall, cellId,
        ordinal: 1, pendingOperationId: null, lastRetainedOperationId: poll0, collected: false,
      },
    },
    closedNativeCustodies: {}, dispatchRequest: {}, formalGrant: null, failure: null,
    lastNativeState, observationIncarnations: [randomUUID()], openingPortions: [],
    request: {
      executionId: execId, mode: 'goal', objective: 'Preserve original work across cutover.',
      developerInstructions: 'Follow exact evidence.', dynamicTools: [],
      environments: [{ environmentId: 'local', cwd: workspaceRoot }],
    },
    createdAt: observedAt, updatedAt: observedAt,
  }
  const statusRow = {
    ...execution,
    requestBindingMetadata: participantRequestBindingMetadata(execution.request),
    pending_native_output_collections: [colKey],
    native_helpers: [{ nativeThreadId: helperThread, nativeCustodyId: helperCustody, pending_native_output_collections: [] }],
  }
  return {
    missionId, releaseSha, storeRoot, execId, participantId, rootThread, rootCustody, helperThread, helperCustody,
    workspaceRoot, colKey, poll0, opId, pollReq, pollResp, operations, results, caller,
    rootRollout, rootStat, helperRollout, helperStat, helperEventLine, cell, containedHelper, managedFailed,
    quotaId, execution, statusRow,
  }
}

test('verifyMaintenanceFamilyBefore and normalizePendingOutputRevision validate combined root cell + contained helper command and reject drift', async t => {
  const root = await fs.mkdtemp(path.join(os.tmpdir(), 'rh-combined-preflight-'))
  t.after(() => fs.rm(root, { recursive: true, force: true }))
  const runtimeDir = path.join(root, 'runtime')
  const observedAt = '2026-12-01T21:00:00.000Z'
  const m = await combinedMaterial(root, runtimeDir, observedAt)
  const before = {
    observed_at: observedAt,
    unit: { MainPID: '100' },
    processes: [{
      pid: 200, ppid: 100, start_ticks: 555, workspace_root: m.workspaceRoot,
      native_runtime: {
        version: '0.169.0', sha256: '8e597746918f3d6c1964e3533a48464a6100f1dcac0dcfc3a33e975d9d87660b',
        approval_policy: 'never', environment: 'local',
      },
      canonical_fds: [
        { fd: 10, path: m.rootRollout, device: m.rootStat.dev, inode: m.rootStat.ino, bytes: m.rootStat.size },
        { fd: 11, path: m.helperRollout, device: m.helperStat.dev, inode: m.helperStat.ino, bytes: m.helperStat.size },
      ],
    }],
  }
  const obligations: MaintenanceObligations = {
    mission_id: m.missionId, release_sha: m.releaseSha, workspace_root: m.storeRoot, runtime_dir: runtimeDir,
    original_pause: { operation_id: 'op-hold' },
    startup_refusals: [], failed_calculations: [], unavailable_calculations: [],
    cells: [m.cell], contained_helper_commands: [m.containedHelper],
  }
  const verified = await verifyMaintenanceFamilyBefore(m.execution, m.statusRow, before, m.quotaId, 'op-hold', obligations, undefined, observedAt)
  assert.deepEqual(verified.open_native_threads, [m.rootThread, m.helperThread].sort())

  // Missing contained_helper_commands fails closed.
  await assert.rejects(
    verifyMaintenanceFamilyBefore(m.execution, m.statusRow, before, m.quotaId, 'op-hold', { ...obligations, contained_helper_commands: [] }, undefined, observedAt),
    /original_pause_incomplete/,
  )
  // Mismatched process_id fails closed.
  await assert.rejects(
    verifyMaintenanceFamilyBefore(m.execution, m.statusRow, before, m.quotaId, 'op-hold',
      { ...obligations, contained_helper_commands: [{ ...m.containedHelper, process_id: '99999' }] }, undefined, observedAt),
    /canonical_terminal_changed/,
  )

  // Live preflight revision normalization allows poll-ordinal progress ONLY on explicitly selected pending cells.
  const advanced = structuredClone(m.execution)
  const poll1 = m.opId(1)
  advanced.nativeCodeModeCollections[m.colKey] = {
    ...advanced.nativeCodeModeCollections[m.colKey]!,
    ordinal: 2, pendingOperationId: poll1, pendingAction: 'poll', lastRetainedOperationId: poll1,
  }
  const norm = normalizePendingOutputRevision(m.execution, advanced, [m.cell])
  assert.ok(norm)
  assert.deepEqual(norm.first.nativeCodeModeCollections, norm.last.nativeCodeModeCollections)
  // Without selecting the cell, poll advancement is NOT normalized.
  const unselected = normalizePendingOutputRevision(m.execution, advanced, [])
  assert.ok(unselected)
  assert.notDeepEqual(unselected.first.nativeCodeModeCollections, unselected.last.nativeCodeModeCollections)
  // Completing the cell, decrementing ordinal, or mutating an immutable binding fails closed.
  const collected = structuredClone(advanced)
  collected.nativeCodeModeCollections[m.colKey]!.collected = true
  assert.equal(normalizePendingOutputRevision(m.execution, collected, [m.cell]), null)
  const backward = structuredClone(m.execution)
  backward.nativeCodeModeCollections[m.colKey]!.ordinal = 0
  assert.equal(normalizePendingOutputRevision(m.execution, backward, [m.cell]), null)
  const changedCell = structuredClone(advanced)
  changedCell.nativeCodeModeCollections[m.colKey]!.cellId = '87'
  assert.equal(normalizePendingOutputRevision(m.execution, changedCell, [m.cell]), null)
})

test('combined pending Code Mode cell on root and contained helper command on completed helper pass live preflight and full stopped recovery', rootStagingLane, async t => {
  const unit = 'vector-mosaic-rh-mission.service'
  const systemctl = (...args: string[]) => execFileSync('/usr/bin/systemctl', args, { encoding: 'utf8', timeout: 20000 }).trim()
  assert.equal(systemctl('show', unit, '-p', 'LoadState', '--value'), 'not-found')
  const collector = fileURLToPath(new URL('../../../ops/rh_stopped_command_scope.py', import.meta.url))
  const collectScope = (phase: string): JsonObject => JSON.parse(execFileSync('/usr/bin/python3', ['-I', '-B', collector, phase, '--unit', unit], { encoding: 'utf8' }))

  const root = await fs.mkdtemp(path.join(os.tmpdir(), 'rh-combined-cutover-'))
  t.after(() => fs.rm(root, { recursive: true, force: true }))
  await fs.chmod(root, 0o755)
  const runtimeDir = path.join(root, 'runtime')
  const proofDir = path.join(root, 'proof')
  const settingsDir = path.join(root, 'etc')
  const observedAt = new Date().toISOString()
  const m = await combinedMaterial(root, runtimeDir, observedAt)
  const releaseRoot = path.join(root, 'releases', m.releaseSha)
  const cliPath = path.join(releaseRoot, RELEASE_CODEX_CLI_RELATIVE_PATH)
  const bridgePath = path.join(releaseRoot, 'scripts', 'tools', 'rh_mission.py')
  const profileId = missionPermissionProfileId(m.missionId, m.releaseSha)
  for (const dir of [path.dirname(cliPath), path.dirname(bridgePath), proofDir, path.join(settingsDir, 'account-selector')]) {
    await fs.mkdir(dir, { recursive: true, mode: 0o755 })
  }
  await fs.copyFile(process.execPath, cliPath, constants.COPYFILE_FICLONE)
  await fs.chmod(cliPath, 0o755)
  await fs.writeFile(bridgePath, 'import signal\nsignal.pause()\n', { mode: 0o444 })
  const scientificStore = path.join(m.storeRoot, 'workspace.sqlite3')
  execFileSync('/usr/bin/python3', ['-c', 'import sqlite3,sys; db=sqlite3.connect(sys.argv[1]); db.execute("pragma user_version=1"); db.close()', scientificStore])
  const storeStat = await fs.stat(scientificStore)

  const finishFile = path.join(root, 'finish')
  const cfgPath = path.join(root, 'cfg.json')
  const launcherPath = path.join(root, 'host.mjs')
  await fs.writeFile(cfgPath, JSON.stringify({
    native: cliPath, bridge: bridgePath, storeRoot: m.storeRoot, missionId: m.missionId,
    runtimeDir, finish: finishFile, files: [m.rootRollout, m.helperRollout],
  }), { mode: 0o444 })
  await fs.writeFile(launcherPath, [
    "import fs from 'node:fs'; import { spawn } from 'node:child_process';",
    "const cfg=JSON.parse(fs.readFileSync(process.argv[2]));",
    "process.on('SIGTERM',()=>{const t=setInterval(()=>{if(fs.existsSync(cfg.finish)){clearInterval(t);process.exit(0)}},20)});",
    "spawn('/usr/bin/python3',['-I','-B',cfg.bridge,'--workspace-root',cfg.storeRoot,'host-bridge-worker','--mission-id',cfg.missionId],{stdio:'ignore'});",
    "const fds=cfg.files.map(f=>fs.openSync(f,'r'));",
    "spawn(cfg.native,['-e','setInterval(()=>{},60000)'],{cwd:cfg.runtimeDir,stdio:['ignore','ignore','ignore',...fds]});",
    "for(const fd of fds) fs.closeSync(fd);",
  ].join('\n'), { mode: 0o444 })

  const seal = async (dir: string, name: string, value: unknown) => {
    const target = path.join(dir, name)
    const raw = JSON.stringify(value) + '\n'
    await fs.writeFile(target, raw, { mode: 0o600, flag: 'wx' })
    return { path: target, sha256: digest(raw) }
  }

  const binding = { mission_id: m.missionId, workspace_root: m.storeRoot, release_sha: m.releaseSha }
  const fullBinding = { ...binding, runtime_dir: runtimeDir }
  const pauseId = 'operator-hold-' + randomUUID()
  const controlDir = path.join(runtimeDir, 'participant-control')
  const forbidden = async (): Promise<never> => { throw new Error('unexpected live call') }
  const control = new ParticipantControl({
    directory: controlDir, binding, accountBinding: 'fixture-account',
    owners: {
      stop: async () => ({ state: 'pending', result: { participant_quiescence: null } }),
      prepareResume: forbidden, prepareRecoverySource: forbidden,
      reconcileOperation: forbidden, readCapacity: forbidden, readAllowance: forbidden,
    },
  })
  const unitPath = path.join('/run/systemd/system', unit)
  await fs.writeFile(unitPath, [
    '[Service]', 'Type=exec', 'User=build-user', 'NoNewPrivileges=yes', 'CapabilityBoundingSet=',
    'PrivateNetwork=yes', 'Delegate=no', 'KillMode=mixed', 'TimeoutStopSec=30',
    'WorkingDirectory=' + releaseRoot, 'ExecStart=' + process.execPath + ' ' + launcherPath + ' ' + cfgPath,
  ].join('\n') + '\n', { flag: 'wx', mode: 0o644 })

  try {
    systemctl('daemon-reload')
    systemctl('start', unit)
    const mainPid = Number(systemctl('show', unit, '-p', 'MainPID', '--value'))
    const readProcesses = async () => {
      const wanted = new Set([m.rootRollout, m.helperRollout])
      const processes: JsonObject[] = []
      const deadline = Date.now() + 10_000
      const boot = Number((await fs.readFile('/proc/stat', 'utf8')).match(/^btime (\d+)$/m)![1])
      const hz = Number(execFileSync('getconf', ['CLK_TCK'], { encoding: 'utf8' }))
      do {
        processes.length = 0
        const kids = (await fs.readFile(`/proc/${mainPid}/task/${mainPid}/children`, 'utf8')).trim()
        for (const pid of [mainPid, ...(kids ? kids.split(/\s+/).map(Number) : [])]) {
          const base = `/proc/${pid}`
          const exe = await fs.readlink(base + '/exe')
          const cwd = await fs.readlink(base + '/cwd')
          const raw = await fs.readFile(base + '/stat', 'utf8')
          const st = raw.slice(raw.lastIndexOf(')') + 2).split(' ')
          const row: JsonObject = {
            pid, exe, cwd, ppid: Number(st[1]), start_ticks: Number(st[19]),
            start_unix_ms: boot * 1000 + Math.floor(Number(st[19]) * 1000 / hz),
            uid: (await fs.stat(base)).uid, canonical_fds: [],
          }
          if (pid !== mainPid && exe === cliPath) {
            row.workspace_root = m.workspaceRoot
            row.permission_profile_id = profileId
            row.native_runtime = {
              version: '0.169.0', sha256: '8e597746918f3d6c1964e3533a48464a6100f1dcac0dcfc3a33e975d9d87660b',
              approval_policy: 'never', environment: 'local',
            }
            for (const fd of await fs.readdir(base + '/fd')) {
              const target = await fs.readlink(`${base}/fd/${fd}`).catch(() => null)
              if (target !== m.rootRollout && target !== m.helperRollout) continue
              const fstat = await fs.stat(`${base}/fd/${fd}`)
              ;(row.canonical_fds as JsonObject[]).push({ fd: Number(fd), path: target, device: fstat.dev, inode: fstat.ino, bytes: fstat.size })
              wanted.delete(target)
            }
          } else if (pid !== mainPid) {
            row.bridge_binding = {
              script: bridgePath, operation: 'host-bridge-worker', workspace_root: m.storeRoot,
              mission_id: m.missionId, project_id: 'project.fixture', runtime_dir: runtimeDir, parent_pid: mainPid,
            }
          }
          processes.push(row)
        }
        if (wanted.size) await delay(30)
      } while (wanted.size && Date.now() < deadline)
      assert.deepEqual([...wanted], [])
      assert.equal(processes.length, 3)
      return processes
    }

    const activeProcesses = await readProcesses()
    await control.recordQuotaSuspension({
      operation_id: m.quotaId, detail: 'Usage limit active.',
      evidence: { account_binding: 'fixture-account', observation_id: randomUUID(), observed_at: observedAt, fresh: true, availability: 'unavailable', reset_at: null },
    })
    await control.execute({
      operation: 'pause', operation_id: pauseId, binding,
      input: { reason: 'operator', detail: 'Hold before cutover.' },
    })
    const pause = await readStoppedParticipantControl(controlDir, binding, pauseId)
    const stateStore = new ParticipantStateStore(path.join(runtimeDir, 'participants.json'), m.missionId)
    await stateStore.load()
    await stateStore.update(s => { s.executions = { [m.execId]: m.execution } })
    await fs.mkdir(path.join(runtimeDir, 'participant-communications'), { mode: 0o700 })
    await new ParticipantDirectionCustody(path.join(runtimeDir, 'participant-directions'), m.missionId).pending()
    const beforeIndex = await stateStore.readHeldRecoveryState()

    const originScope = collectScope('before')
    const physicalHost = { boot_id: originScope.boot_id, nodename: os.hostname(), machine_id_sha256: digest(String(originScope.machine_id)) }
    const activeBefore = { observed_at: new Date().toISOString(), physical_host: physicalHost, unit: originScope.unit, processes: activeProcesses, mission_id: m.missionId }
    const accountSel = { registration_id: 'saved-account', native_account_id: 'fixture-account', selection_revision: 3 }
    await seal(settingsDir, 'active-mission.json', fullBinding)
    await seal(path.join(settingsDir, 'account-selector'), 'selection.json', {
      pending: null, selected_account_id: accountSel.registration_id,
      revision: accountSel.selection_revision, observation: { account_id: accountSel.native_account_id },
    })
    const statusPayload = {
      result: {
        state: pause.state, binding,
        host: {
          initialized: true, closed: false, recovery: { status: 'ready' }, retained_readers: [],
          participants: {
            mission_id: m.missionId, restriction_active: true, unresolved_material_custody: [],
            pending_direction_operations: [], executions: [m.statusRow],
          },
        },
      },
    }
    const statusRef = await seal(proofDir, 'status.json', statusPayload)
    const beforeRef = await seal(proofDir, 'before.json', activeBefore)
    const scopeBeforeRef = await seal(proofDir, 'scope-before.json', originScope)
    const obligationsRef = await seal(proofDir, 'obligations.json', {
      startup_refusals: [], failed_calculations: [],
      cells: [m.cell], contained_helper_commands: [m.containedHelper],
    })
    const captureRef = await seal(proofDir, 'capture.json', {
      schema: 'rh.maintenance_held_before_cut.v1', binding: fullBinding, original_pause: pauseId,
      invocation: (originScope.unit as JsonObject).InvocationID, source_selection: accountSel, role1_goal: 'goal-1',
      scientific: { store_device: storeStat.dev, store_inode: storeStat.ino, role1_holder: m.participantId, holder_generation: 1, role1_thread: m.rootThread, role1_goal: 'goal-1' },
      cohort: { workers: [{ identity: { executionId: m.execId, nativeThreadId: m.rootThread, launchId: m.execution.launchId, participantId: m.participantId, responsibilityId: m.execution.responsibilityId, assignmentId: null, role: 'role1' } }] },
      evidence: { status: statusRef, processes_before: beforeRef, scope_before: scopeBeforeRef, obligations: obligationsRef },
    })

    // Phase A: Live preflight CLI passes under operator hold for the combined execution.
    const preflightCli = fileURLToPath(new URL('./participant-maintenance-preflight.js', import.meta.url))
    const preflightOut = spawnSync('bwrap', [
      '--die-with-parent', '--ro-bind', '/', '/', '--tmpfs', '/etc',
      '--ro-bind', '/etc/machine-id', '/etc/machine-id',
      '--ro-bind', settingsDir, '/etc/vector-mosaic/rh-mission',
      '--', process.execPath, preflightCli, captureRef.path, captureRef.sha256,
    ], { encoding: 'utf8' })
    assert.ifError(preflightOut.error)
    assert.equal(preflightOut.status, 0, preflightOut.stdout + preflightOut.stderr)
    const preflightReply = JSON.parse(preflightOut.stdout)
    assert.equal(preflightReply.status, 'held_before_verified')
    assert.equal(preflightReply.open_families, 1)
    assert.equal(preflightReply.original_threads, 2)

    // Phase B: Stop service and execute full stopped recovery (inspect -> apply -> read -> validateParticipantRecoveryReferences).
    systemctl('stop', '--no-block', unit)
    const stopDeadline = Date.now() + 3000
    while (systemctl('show', unit, '-p', 'ActiveState', '--value') === 'active' && Date.now() < stopDeadline) await delay(20)
    const stoppingScope = collectScope('before')
    const stoppingBefore = { observed_at: new Date().toISOString(), physical_host: physicalHost, unit: stoppingScope.unit, processes: await readProcesses(), mission_id: m.missionId }
    await fs.writeFile(finishFile, '')
    systemctl('stop', unit)
    const afterScope = collectScope('after')
    const afterCensus = {
      observed_at: new Date().toISOString(), unit: afterScope.unit, processes: [], physical_host: physicalHost,
      original_invocation_id: (stoppingScope.unit as JsonObject).InvocationID,
      original_control_group: (stoppingScope.unit as JsonObject).ControlGroup,
      original_identities_checked: stoppingBefore.processes.length,
    }
    const stoppingBeforeRef = await seal(proofDir, 'stopping-before.json', stoppingBefore)
    const afterRef = await seal(proofDir, 'after.json', afterCensus)
    const serviceScopeRef = await seal(proofDir, 'service-scope.json', {
      schema: 'workstation_control.command_scope_closure.v1', before: stoppingScope, after: afterScope,
    })

    const request: Omit<StoppedParticipantRecoveryRequest, 'evidence'> = {
      schema_version: 'workstation_control.rh_stopped_participant_recovery_request.v1',
      ...fullBinding, operation_id: 'recover-' + randomUUID(),
      anchor_execution_id: m.execId, participant_index_sha256: beforeIndex.participantIndexSha256,
      original_pause: { operation_id: pauseId, revision: pause.state.revision, state_sha256: pause.stateSha256, operation_sha256: pause.operationSha256 },
      input_reconciliations: [], collection_reconciliations: [],
      contained_pending_outputs: {
        cells: [m.cell],
        contained_helper_commands: [m.containedHelper],
        status: statusRef, processes_before: stoppingBeforeRef, processes_after: afterRef, service_scope: serviceScopeRef,
      },
    }

    // Negative tests fail closed before any mutation.
    const withoutHelper = structuredClone(request)
    delete withoutHelper.contained_pending_outputs!.contained_helper_commands
    await assert.rejects(inspectStoppedParticipantRecovery(withoutHelper), /original_pause_incomplete/)
    const wrongPid = structuredClone(request)
    wrongPid.contained_pending_outputs!.contained_helper_commands![0]!.process_id = '99999'
    await assert.rejects(inspectStoppedParticipantRecovery(wrongPid), /canonical_terminal_changed/)
    const emptyHelpers = structuredClone(request)
    emptyHelpers.contained_pending_outputs!.contained_helper_commands = []
    await assert.rejects(inspectStoppedParticipantRecovery(emptyHelpers), /maintenance_inventory_invalid/)
    const dupHelpers = structuredClone(request)
    dupHelpers.contained_pending_outputs!.contained_helper_commands = [m.containedHelper, m.containedHelper]
    await assert.rejects(inspectStoppedParticipantRecovery(dupHelpers), /contained_helper_inventory_invalid/)

    const inspected = await inspectStoppedParticipantRecovery(request)
    assert.equal(inspected.status, 'ready')
    assert.equal((await stateStore.readStoppedRecoveryState()).participantIndexSha256, beforeIndex.participantIndexSha256)

    const applied = await applyStoppedParticipantRecovery(request)
    assert.equal(applied.status, 'completed')
    assert.deepEqual(await readStoppedParticipantRecovery(request), applied)
    assert.deepEqual(await applyStoppedParticipantRecovery(request), applied)

    const closedState = (await stateStore.readStoppedRecoveryState()).state.executions[m.execId]!
    const closedRoot = closedState.closedNativeCustodies[m.rootCustody]!
    assert.ok(closedRoot)
    assert.equal(closedRoot.finalCommandSequence, 0)
    const closedHelper = closedState.nativeHelpers![m.helperThread]!.closedNativeCustodies[m.helperCustody]!
    assert.ok(closedHelper)
    assert.equal(closedHelper.finalCommandSequence, 1)
    assert.deepEqual(closedHelper.commands, [{
      ...m.managedFailed, descendantStatus: 'settled', canonicalStartupFailureSha256: m.containedHelper.canonical_item.sha256,
    }])
    const resolvedCollection = closedState.nativeCodeModeCollections[m.colKey]!
    assert.equal(resolvedCollection.resolution?.kind, 'interrupted_by_service_closure')

    await validateParticipantRecoveryReferences(closedState, m.operations, m.results)
  } finally {
    try { await fs.writeFile(finishFile, ''); systemctl('stop', unit) }
    finally { await fs.unlink(unitPath).catch(() => {}); systemctl('daemon-reload'); await control.close() }
  }
})

test('suspended parked peer with failed_without_receipt passes live preflight, archives failed_registration, and replays cleanly on read', rootStagingLane, async t => {
  const unit = 'vector-mosaic-rh-mission.service'
  const systemctl = (...args: string[]) => execFileSync('/usr/bin/systemctl', args, { encoding: 'utf8', timeout: 20000 }).trim()
  assert.equal(systemctl('show', unit, '-p', 'LoadState', '--value'), 'not-found')
  const collector = fileURLToPath(new URL('../../../ops/rh_stopped_command_scope.py', import.meta.url))
  const collectScope = (phase: string): JsonObject => JSON.parse(execFileSync('/usr/bin/python3', ['-I', '-B', collector, phase, '--unit', unit], { encoding: 'utf8' }))

  const root = await fs.mkdtemp(path.join(os.tmpdir(), 'rh-parked-failed-cutover-'))
  t.after(() => fs.rm(root, { recursive: true, force: true }))
  await fs.chmod(root, 0o755)
  const runtimeDir = path.join(root, 'runtime')
  const proofDir = path.join(root, 'proof')
  const settingsDir = path.join(root, 'etc')
  const observedAt = new Date().toISOString()
  const m = await combinedMaterial(root, runtimeDir, observedAt)

  const peerExecId = 'feedface-35de-427f-84a4-d79874af6850'
  const peerParticipantId = 'participant-' + peerExecId
  const peerThread = 'feedface-8a04-72e4-bb54-c253e1736a75'
  const peerCustody = 'peer-custody-' + peerExecId
  const peerWorkspace = path.join(root, 'workspaces', peerExecId)
  await fs.mkdir(peerWorkspace, { recursive: true, mode: 0o755 })
  const peerRollout = path.join(root, `rollout-2026-12-01T00-00-02-${peerThread}.jsonl`)
  await fs.writeFile(peerRollout, JSON.stringify({ type: 'session_meta', payload: { id: peerThread } }) + '\n', { mode: 0o644 })

  const runToken = randomUUID(), peerTurn = 'peer-turn-1', peerItem = 'peer-calc-item', peerProcId = '62999'
  const calcPlan: CalculationPlan = {
    calculationId: 'parked-failed-calc-1', runToken, purpose: 'Finite local calculation without receipt',
    command: 'node calc.cjs ' + runToken, cwd: peerWorkspace,
    source: { reference: path.join(peerWorkspace, 'calc.cjs'), identity: 'peer-src-1' },
    parameters: { k: 7 }, inputs: [],
    progress: { reference: path.join(peerWorkspace, 'progress.log'), identity: runToken },
    stop: { action: 'interrupt' },
    qualification: {
      sourceIdentity: 'peer-src-1', evidence: [{ reference: 'fixture', identity: 'fixture' }],
      stoppingMechanism: 'interrupt', resumptionMechanism: 'receipt', repeatedWorkBound: '1 batch', compatibility: 'same',
    },
    stateReceiptPath: path.join(peerWorkspace, 'receipt.json'),
    resume: { owner: 'researcher', instructions: 'resume', needed: [] },
    quotaPolicy: 'finish_local',
  }
  let peerLaunched = false
  const calcOwners: CalculationOwners = {
    async authorizeRegistration() {},
    async readPlanSupport(_c, actualPlan) {
      return { state: 'supported', planDigest: calculationPlanDigest(actualPlan), evidence: { owner: 'fixture' } }
    },
    workspaceRoot: () => peerWorkspace,
    async captureLaunchScope() { return { custodyId: peerCustody, afterCommandSequence: 0 } },
    async authorizeDelivery() {},
    async publishDelivery(_a, _b, publish) { await publish() },
    async findOriginal(actual) {
      return {
        fresh: true, complete: true,
        matches: peerLaunched ? [{ target: { ...actual, turnId: peerTurn, itemId: peerItem, processId: peerProcId }, cwd: peerWorkspace, command: calcPlan.command, sourceCommandMatches: true }] : [],
      }
    },
    async admissionHeld() { return true },
    async publishRegistration(_a, _b, publish) { await publish() },
    async control(_target, operation): Promise<ManagedParticipantCommandOutcome> {
      return {
        executionId: peerExecId, custodyId: peerCustody, operationId: operation.operationId, state: 'completed', reason: null,
        result: {
          itemId: peerItem, processId: peerProcId, turnId: peerTurn, output: '', totalOutputBytes: 0, omittedOutputBytes: 0,
          outputScope: 'retained_head_tail_snapshot', exited: true, exitCode: 1, controlApplied: false,
          descendantStatus: 'settled', error: null, snapshotMode: 'current', sourceCommandMatches: true,
        },
      }
    },
  }
  const calcStore = new ParticipantCalculations({
    directory: path.join(runtimeDir, 'participant-calculations'),
    missionId: m.missionId, owners: calcOwners,
  })
  const peerCaller: ParticipantBinding = { participantId: peerParticipantId, executionId: peerExecId, nativeThreadId: peerThread }
  await calcStore.register('reg-peer-failed', peerCaller, calcPlan)
  peerLaunched = true

  const releaseRoot = path.join(root, 'releases', m.releaseSha)
  const cliPath = path.join(releaseRoot, RELEASE_CODEX_CLI_RELATIVE_PATH)
  const bridgePath = path.join(releaseRoot, 'scripts', 'tools', 'rh_mission.py')
  const profileId = missionPermissionProfileId(m.missionId, m.releaseSha)
  for (const dir of [path.dirname(cliPath), path.dirname(bridgePath), proofDir, path.join(settingsDir, 'account-selector')]) {
    await fs.mkdir(dir, { recursive: true, mode: 0o755 })
  }
  await fs.copyFile(process.execPath, cliPath, constants.COPYFILE_FICLONE)
  await fs.chmod(cliPath, 0o755)
  await fs.writeFile(bridgePath, 'import signal\nsignal.pause()\n', { mode: 0o444 })
  const scientificStore = path.join(m.storeRoot, 'workspace.sqlite3')
  execFileSync('/usr/bin/python3', ['-c', 'import sqlite3,sys; db=sqlite3.connect(sys.argv[1]); db.execute("pragma user_version=1"); db.close()', scientificStore])
  const storeStat = await fs.stat(scientificStore)

  const finishFile = path.join(root, 'finish')
  const cfgPath = path.join(root, 'cfg.json')
  const launcherPath = path.join(root, 'host.mjs')
  await fs.writeFile(cfgPath, JSON.stringify({
    native: cliPath, bridge: bridgePath, storeRoot: m.storeRoot, missionId: m.missionId,
    runtimeDir, finish: finishFile,
    families: [
      { workspace: m.workspaceRoot, files: [m.rootRollout, m.helperRollout] },
      { workspace: peerWorkspace, files: [peerRollout] },
    ],
  }), { mode: 0o444 })
  await fs.writeFile(launcherPath, [
    "import fs from 'node:fs'; import { spawn } from 'node:child_process';",
    "const cfg=JSON.parse(fs.readFileSync(process.argv[2]));",
    "process.on('SIGTERM',()=>{const t=setInterval(()=>{if(fs.existsSync(cfg.finish)){clearInterval(t);process.exit(0)}},20)});",
    "spawn('/usr/bin/python3',['-I','-B',cfg.bridge,'--workspace-root',cfg.storeRoot,'host-bridge-worker','--mission-id',cfg.missionId],{stdio:'ignore'});",
    "for (const fam of cfg.families) {",
    "  const fds=fam.files.map(f=>fs.openSync(f,'r'));",
    "  spawn(cfg.native,['-e','setInterval(()=>{},60000)'],{cwd:cfg.runtimeDir,stdio:['ignore','ignore','ignore',...fds]});",
    "  for(const fd of fds) fs.closeSync(fd);",
    "}",
  ].join('\n'), { mode: 0o444 })

  const seal = async (dir: string, name: string, value: unknown) => {
    const target = path.join(dir, name)
    const raw = JSON.stringify(value) + '\n'
    await fs.writeFile(target, raw, { mode: 0o600, flag: 'wx' })
    return { path: target, sha256: digest(raw) }
  }

  const binding = { mission_id: m.missionId, workspace_root: m.storeRoot, release_sha: m.releaseSha }
  const fullBinding = { ...binding, runtime_dir: runtimeDir }
  const pauseId = 'operator-hold-' + randomUUID()
  const shutdownPauseId = 'operator-shutdown-' + randomUUID()
  const controlDir = path.join(runtimeDir, 'participant-control')
  const forbidden = async (): Promise<never> => { throw new Error('unexpected live call') }
  const control = new ParticipantControl({
    directory: controlDir, binding, accountBinding: 'fixture-account',
    owners: {
      stop: async () => ({ state: 'pending', result: { participant_quiescence: null } }),
      prepareResume: forbidden, prepareRecoverySource: forbidden,
      reconcileOperation: forbidden, readCapacity: forbidden, readAllowance: forbidden,
    },
  })
  const unitPath = path.join('/run/systemd/system', unit)
  await fs.writeFile(unitPath, [
    '[Service]', 'Type=exec', 'User=build-user', 'NoNewPrivileges=yes', 'CapabilityBoundingSet=',
    'PrivateNetwork=yes', 'Delegate=no', 'KillMode=mixed', 'TimeoutStopSec=30',
    'WorkingDirectory=' + releaseRoot, 'ExecStart=' + process.execPath + ' ' + launcherPath + ' ' + cfgPath,
  ].join('\n') + '\n', { flag: 'wx', mode: 0o644 })

  try {
    systemctl('daemon-reload')
    systemctl('start', unit)
    const mainPid = Number(systemctl('show', unit, '-p', 'MainPID', '--value'))
    const readProcesses = async () => {
      const wanted = new Set([m.rootRollout, m.helperRollout, peerRollout])
      const processes: JsonObject[] = []
      const deadline = Date.now() + 10_000
      const boot = Number((await fs.readFile('/proc/stat', 'utf8')).match(/^btime (\d+)$/m)![1])
      const hz = Number(execFileSync('getconf', ['CLK_TCK'], { encoding: 'utf8' }))
      do {
        processes.length = 0
        const kids = (await fs.readFile(`/proc/${mainPid}/task/${mainPid}/children`, 'utf8')).trim()
        for (const pid of [mainPid, ...(kids ? kids.split(/\s+/).map(Number) : [])]) {
          const base = `/proc/${pid}`
          const exe = await fs.readlink(base + '/exe')
          const cwd = await fs.readlink(base + '/cwd')
          const raw = await fs.readFile(base + '/stat', 'utf8')
          const st = raw.slice(raw.lastIndexOf(')') + 2).split(' ')
          const row: JsonObject = {
            pid, exe, cwd, ppid: Number(st[1]), start_ticks: Number(st[19]),
            start_unix_ms: boot * 1000 + Math.floor(Number(st[19]) * 1000 / hz),
            uid: (await fs.stat(base)).uid, canonical_fds: [],
          }
          if (pid !== mainPid && exe === cliPath) {
            for (const fd of await fs.readdir(base + '/fd')) {
              const target = await fs.readlink(`${base}/fd/${fd}`).catch(() => null)
              if (target !== m.rootRollout && target !== m.helperRollout && target !== peerRollout) continue
              const fstat = await fs.stat(`${base}/fd/${fd}`)
              ;(row.canonical_fds as JsonObject[]).push({ fd: Number(fd), path: target, device: fstat.dev, inode: fstat.ino, bytes: fstat.size })
              wanted.delete(target)
            }
            const fds = row.canonical_fds as JsonObject[]
            row.workspace_root = fds.some(f => f.path === peerRollout) ? peerWorkspace : m.workspaceRoot
            row.permission_profile_id = profileId
            row.native_runtime = {
              version: '0.169.0', sha256: '8e597746918f3d6c1964e3533a48464a6100f1dcac0dcfc3a33e975d9d87660b',
              approval_policy: 'never', environment: 'local',
            }
          } else if (pid !== mainPid) {
            row.bridge_binding = {
              script: bridgePath, operation: 'host-bridge-worker', workspace_root: m.storeRoot,
              mission_id: m.missionId, project_id: 'project.fixture', runtime_dir: runtimeDir, parent_pid: mainPid,
            }
          }
          processes.push(row)
        }
        if (wanted.size) await delay(30)
      } while (wanted.size && Date.now() < deadline)
      assert.deepEqual([...wanted], [])
      assert.equal(processes.length, 4)
      return processes
    }

    await control.recordQuotaSuspension({
      operation_id: m.quotaId, detail: 'Usage limit active.',
      evidence: { account_binding: 'fixture-account', observation_id: randomUUID(), observed_at: observedAt, fresh: true, availability: 'unavailable', reset_at: null },
    })
    await control.execute({
      operation: 'pause', operation_id: pauseId, binding,
      input: { reason: 'operator', detail: 'Hold before cutover.' },
    })
    const pause = await readStoppedParticipantControl(controlDir, binding, pauseId)
    await delay(5)
    const peerObservedAt = new Date().toISOString()
    const firstCalcObs = await calcStore.stop(peerExecId, calcPlan.calculationId, pauseId)
    assert.equal(firstCalcObs.state, 'pending')
    const peerReport1: JsonObject = { calculation_id: calcPlan.calculationId, ...firstCalcObs, state: 'failed_without_receipt' }
    const makePeerNative = (when: string) => ({
      executionId: peerExecId, threadId: peerThread, mode: 'goal', observedAt: when, freshness: 'fresh', lifecycle: 'suspended',
      goalStatus: 'paused', activeTurnId: null, threadStatus: { type: 'idle' }, latestTurn: { id: peerTurn, status: 'completed' },
      pendingOwnerOperations: 0, uncertainInputs: [], readErrors: [], commandCoverage: 'connection_lifetime',
      commands: [{ itemId: peerItem, turnId: peerTurn, processId: peerProcId, status: 'failed', exitCode: 1, descendantStatus: 'settled' }],
      internalHelpers: [],
      control: {
        executionId: peerExecId, custodyId: peerCustody, held: true, helpersCoverage: 'current_family_incarnation',
        helperGeneration: 0, helperMembers: [], familyAdmittedTools: 0, familyActiveInference: 0,
        familyWaitingInference: 0, familyActiveOwnerOperations: 0, admittedTools: 0, blockedTools: 0,
        waitingInference: 0, activeInference: 0, activeOwnerOperations: 0, admittedToolCalls: [],
        unresolvedCodeModeExecutions: [], commandSequence: 1,
      },
    })
    const peerExecution: ParticipantExecutionRecord = {
      participantId: peerParticipantId, executionId: peerExecId, nativeThreadId: peerThread, nativeCustodyId: peerCustody,
      workspaceRoot: peerWorkspace, role: 'researcher', phase: 'suspended', launchId: 'launch-' + peerExecId,
      dispatchId: 'dispatch-' + peerExecId, originalOperationId: 'orig-' + peerExecId, disposition: 'continue',
      assignmentId: null, responsibilityId: m.missionId + '.researcher',
      nativeHelpers: {}, nativeCodeModeCollections: {}, closedNativeCustodies: {},
      dispatchRequest: {}, formalGrant: null, failure: null,
      lastNativeState: {
        state: 'parked', pause_operation_id: pauseId, participant: makePeerNative(peerObservedAt),
        calculations: {
          observed_at: peerObservedAt, command_coverage: 'connection_lifetime', status: 'ready',
          calculations: [peerReport1], unregistered_pending_commands: [], unresolved_native_helpers: [],
        },
        nativeOutputs: { execution_id: peerExecId, status: 'ready', receipts: [], pending: [] },
      },
      observationIncarnations: [randomUUID()], openingPortions: [],
      request: {
        executionId: peerExecId, mode: 'goal', objective: 'Preserve failed-without-receipt peer.',
        developerInstructions: 'Follow exact evidence.', dynamicTools: [],
        environments: [{ environmentId: 'local', cwd: peerWorkspace }],
      },
      createdAt: peerObservedAt, updatedAt: peerObservedAt,
    }
    const peerStatusRow: JsonObject = {
      ...peerExecution, lastNativeState: structuredClone(peerExecution.lastNativeState),
      requestBindingMetadata: participantRequestBindingMetadata(peerExecution.request),
      pending_native_output_collections: [], native_helpers: [],
    }

    const activeProcesses = await readProcesses()
    const stateStore = new ParticipantStateStore(path.join(runtimeDir, 'participants.json'), m.missionId)
    await stateStore.load()
    await stateStore.update(s => { s.executions = { [m.execId]: m.execution, [peerExecId]: peerExecution } })
    await fs.mkdir(path.join(runtimeDir, 'participant-communications'), { mode: 0o700 })
    await new ParticipantDirectionCustody(path.join(runtimeDir, 'participant-directions'), m.missionId).pending()

    const originScope = collectScope('before')
    const physicalHost = { boot_id: originScope.boot_id, nodename: os.hostname(), machine_id_sha256: digest(String(originScope.machine_id)) }
    const activeBefore = { observed_at: new Date().toISOString(), physical_host: physicalHost, unit: originScope.unit, processes: activeProcesses, mission_id: m.missionId }
    const accountSel = { registration_id: 'saved-account', native_account_id: 'fixture-account', selection_revision: 3 }
    await seal(settingsDir, 'active-mission.json', fullBinding)
    await seal(path.join(settingsDir, 'account-selector'), 'selection.json', {
      pending: null, selected_account_id: accountSel.registration_id,
      revision: accountSel.selection_revision, observation: { account_id: accountSel.native_account_id },
    })
    const statusPayload = {
      result: {
        state: pause.state, binding,
        host: {
          initialized: true, closed: false, recovery: { status: 'ready' }, retained_readers: [],
          participants: {
            mission_id: m.missionId, restriction_active: true, unresolved_material_custody: [],
            pending_direction_operations: [], executions: [m.statusRow, peerStatusRow],
          },
        },
      },
    }
    const statusRef = await seal(proofDir, 'status.json', statusPayload)
    const beforeRef = await seal(proofDir, 'before.json', activeBefore)
    const scopeBeforeRef = await seal(proofDir, 'scope-before.json', originScope)
    const obligationsRef = await seal(proofDir, 'obligations.json', {
      startup_refusals: [], failed_calculations: [],
      cells: [m.cell], contained_helper_commands: [m.containedHelper],
    })
    const captureRef = await seal(proofDir, 'capture.json', {
      schema: 'rh.maintenance_held_before_cut.v1', binding: fullBinding, original_pause: pauseId,
      invocation: (originScope.unit as JsonObject).InvocationID, source_selection: accountSel, role1_goal: 'goal-1',
      scientific: { store_device: storeStat.dev, store_inode: storeStat.ino, role1_holder: m.participantId, holder_generation: 1, role1_thread: m.rootThread, role1_goal: 'goal-1' },
      cohort: {
        workers: [
          { identity: { executionId: m.execId, nativeThreadId: m.rootThread, launchId: m.execution.launchId, participantId: m.participantId, responsibilityId: m.execution.responsibilityId, assignmentId: null, role: 'role1' } },
          { identity: { executionId: peerExecId, nativeThreadId: peerThread, launchId: peerExecution.launchId, participantId: peerParticipantId, responsibilityId: peerExecution.responsibilityId, assignmentId: null, role: 'researcher' } },
        ],
      },
      evidence: { status: statusRef, processes_before: beforeRef, scope_before: scopeBeforeRef, obligations: obligationsRef },
    })

    // Phase A: Live preflight CLI passes with failed_calculations: [] for the suspended/parked failed_without_receipt peer.
    const preflightCli = fileURLToPath(new URL('./participant-maintenance-preflight.js', import.meta.url))
    const preflightOut = spawnSync('bwrap', [
      '--die-with-parent', '--ro-bind', '/', '/', '--tmpfs', '/etc',
      '--ro-bind', '/etc/machine-id', '/etc/machine-id',
      '--ro-bind', settingsDir, '/etc/vector-mosaic/rh-mission',
      '--', process.execPath, preflightCli, captureRef.path, captureRef.sha256,
    ], { encoding: 'utf8' })
    assert.ifError(preflightOut.error)
    assert.equal(preflightOut.status, 0, preflightOut.stdout + preflightOut.stderr)
    const preflightReply = JSON.parse(preflightOut.stdout)
    assert.equal(preflightReply.status, 'held_before_verified')
    assert.equal(preflightReply.open_families, 2)
    assert.equal(preflightReply.original_threads, 3)

    // Phase B: Simulate shutdown repolling the parked peer under repeatedStop with a fresh poll UUID.
    await delay(10)
    await control.execute({
      operation: 'pause', operation_id: shutdownPauseId, binding,
      input: { reason: 'operator', detail: 'Native operator requested this Host to stop.' },
    })
    await delay(10)
    const repolledCalcObs = await calcStore.stop(peerExecId, calcPlan.calculationId, shutdownPauseId)
    assert.equal(repolledCalcObs.state, 'pending')
    assert.notEqual(repolledCalcObs.nativeOutcome!.operationId, firstCalcObs.nativeOutcome!.operationId)
    const peerRecordOnDisk = (await calcStore.read(peerExecId, calcPlan.calculationId))!
    assert.equal(peerRecordOnDisk.observation?.state, 'pending')
    const peerRepolledAt = new Date().toISOString()
    const peerReport2: JsonObject = { calculation_id: calcPlan.calculationId, ...repolledCalcObs, state: 'failed_without_receipt' }
    await stateStore.update(s => {
      s.executions[peerExecId]!.lastNativeState = {
        state: 'parked', pause_operation_id: shutdownPauseId, participant: makePeerNative(peerRepolledAt),
        calculations: {
          observed_at: peerRepolledAt, command_coverage: 'connection_lifetime', status: 'ready',
          calculations: [peerReport2], unregistered_pending_commands: [], unresolved_native_helpers: [],
        },
        nativeOutputs: { execution_id: peerExecId, status: 'ready', receipts: [], pending: [] },
      }
      s.executions[peerExecId]!.updatedAt = peerRepolledAt
    })
    const pauseAfterShutdown = await readStoppedParticipantControl(controlDir, binding, pauseId)
    const shutdownStatusRef = await seal(proofDir, 'shutdown-status.json', {
      result: {
        ...statusPayload.result,
        state: pauseAfterShutdown.state,
      },
    })
    const beforeIndex = await stateStore.readStoppedRecoveryState()

    systemctl('stop', '--no-block', unit)
    const stopDeadline = Date.now() + 3000
    while (systemctl('show', unit, '-p', 'ActiveState', '--value') === 'active' && Date.now() < stopDeadline) await delay(20)
    await delay(10)
    const stoppingScope = collectScope('before')
    const stoppingBefore = { observed_at: new Date().toISOString(), physical_host: physicalHost, unit: stoppingScope.unit, processes: await readProcesses(), mission_id: m.missionId }
    await fs.writeFile(finishFile, '')
    systemctl('stop', unit)
    const afterScope = collectScope('after')
    const afterCensus = {
      observed_at: new Date().toISOString(), unit: afterScope.unit, processes: [], physical_host: physicalHost,
      original_invocation_id: (stoppingScope.unit as JsonObject).InvocationID,
      original_control_group: (stoppingScope.unit as JsonObject).ControlGroup,
      original_identities_checked: stoppingBefore.processes.length,
    }
    const stoppingBeforeRef = await seal(proofDir, 'stopping-before.json', stoppingBefore)
    const afterRef = await seal(proofDir, 'after.json', afterCensus)
    const serviceScopeRef = await seal(proofDir, 'service-scope.json', {
      schema: 'workstation_control.command_scope_closure.v1', before: stoppingScope, after: afterScope,
    })

    const request: Omit<StoppedParticipantRecoveryRequest, 'evidence'> = {
      schema_version: 'workstation_control.rh_stopped_participant_recovery_request.v1',
      ...fullBinding, operation_id: 'recover-' + randomUUID(),
      anchor_execution_id: m.execId, participant_index_sha256: beforeIndex.participantIndexSha256,
      original_pause: {
        operation_id: pauseId, revision: pauseAfterShutdown.state.revision,
        state_sha256: pauseAfterShutdown.stateSha256, operation_sha256: pauseAfterShutdown.operationSha256,
      },
      input_reconciliations: [], collection_reconciliations: [],
      contained_pending_outputs: {
        cells: [m.cell],
        contained_helper_commands: [m.containedHelper],
        status: shutdownStatusRef, processes_before: stoppingBeforeRef, processes_after: afterRef, service_scope: serviceScopeRef,
      },
    }

    // Negative check before apply: present receipt file rejects inspection.
    await fs.writeFile(calcPlan.stateReceiptPath, '{}')
    await assert.rejects(inspectStoppedParticipantRecovery(request), /failed_calculation_unconfirmed/)
    await fs.unlink(calcPlan.stateReceiptPath)

    const inspected = await inspectStoppedParticipantRecovery(request)
    assert.equal(inspected.status, 'ready')
    assert.deepEqual(inspected.recovered_execution_ids, [m.execId, peerExecId].sort())

    const applied = await applyStoppedParticipantRecovery(request)
    assert.equal(applied.status, 'completed')
    assert.deepEqual(await readStoppedParticipantRecovery(request), applied)
    assert.deepEqual(await applyStoppedParticipantRecovery(request), applied)

    const closedPeer = (await stateStore.readStoppedRecoveryState()).state.executions[peerExecId]!
    const peerRecoveryRef = closedPeer.closedNativeCustodyRecovery![peerCustody]!.recovery
    const peerEvidence = await m.results.readComplete(peerRecoveryRef.evidence.handle, peerCaller, peerRecoveryRef.evidence.payloadSha256)
    const peerOriginal = (peerEvidence.originals as JsonObject[])[0]!
    const peerCalcs = peerOriginal.calculations as JsonObject[]
    assert.equal(peerCalcs.length, 1)
    assert.equal(peerCalcs[0]!.calculation_id, calcPlan.calculationId)
    assert.equal(peerCalcs[0]!.absent_receipt_path, calcPlan.stateReceiptPath)
    assert.equal(peerCalcs[0]!.registration_sha256, participantDigest(peerRecordOnDisk))
    assert.equal(peerCalcs[0]!.report_sha256, participantDigest(peerReport2))
    assert.deepEqual(peerCalcs[0]!.failed_registration, peerRecordOnDisk)

    // Post-restart admission replay remains invariant even if a receipt file later appears on disk.
    await fs.writeFile(calcPlan.stateReceiptPath, '{"later":true}')
    await validateParticipantRecoveryReferences(closedPeer, m.operations, m.results)
  } finally {
    try { await fs.writeFile(finishFile, ''); systemctl('stop', unit) }
    finally { await fs.unlink(unitPath).catch(() => {}); systemctl('daemon-reload'); await control.close() }
  }
})

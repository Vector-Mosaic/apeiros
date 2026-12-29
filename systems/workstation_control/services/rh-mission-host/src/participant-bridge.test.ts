import assert from 'node:assert/strict'
import { execFileSync } from 'node:child_process'
import fs from 'node:fs'
import os from 'node:os'
import path from 'node:path'
import test from 'node:test'
import { fileURLToPath } from 'node:url'

import { resolvePythonExecutable } from './participant-bridge.fixture.js'
import {
  MissionBridgeError,
  PythonMissionBridge,
  type BridgeCommandResult,
  type BridgeCommandOptions,
  type BridgeCommandRunner,
  type CheckpointSourceProgress,
  type JsonObject,
  type MissionBridgeConfig,
  type OrganizationOperationRequest,
  type ParticipantBinding,
  type RecoverySourceRequest,
  type RecoverySourceFinalizerObservation,
} from './mission-bridge.js'

const PARTICIPANT: ParticipantBinding = {
  participantId: 'participant.executive-a',
  executionId: 'execution.a.1',
  nativeThreadId: 'thread.a.1',
}
const WIRE_PARTICIPANT = {
  participant_id: PARTICIPANT.participantId,
  execution_id: PARTICIPANT.executionId,
  native_thread_id: PARTICIPANT.nativeThreadId,
}
const ORGANIZATION_REQUEST: OrganizationOperationRequest = {
  operation_id: 'operation.original',
  operation: 'revise_assignment',
  input: { assignment_id: 'assignment.a', expected_revision: 1 },
}
const SUCCESS: BridgeCommandResult = {
  exitCode: 0, terminationSignal: null, stdout: '', stderr: '', stderrTruncated: false,
}
const RECOVERY_CUT = {
  project_commit: 17, root_digest: '1'.repeat(64), canonical_authority_digest: '2'.repeat(64),
  source_root_identity: '3'.repeat(64),
}
const RECOVERY_REQUEST: RecoverySourceRequest = {
  operation_id: 'recovery.original', mission_id: 'mission.rh', expected_release_sha: 'a'.repeat(40),
  expected_workspace_root_identity: RECOVERY_CUT.source_root_identity, protected_cut: RECOVERY_CUT,
  protected_position: null,
}

function fixture(): { root: string; config: MissionBridgeConfig } {
  const root = fs.mkdtempSync(path.join(os.tmpdir(), 'rh-participant-bridge-'))
  const runtimeDir = path.join(root, 'runtime')
  const repoRoot = path.join(root, 'release')
  const missionWorkspaceRoot = path.join(root, 'workspace')
  for (const directory of [runtimeDir, repoRoot, missionWorkspaceRoot]) fs.mkdirSync(directory)
  return {
    root,
    config: {
      repoRoot, releaseSha: 'a'.repeat(40), missionWorkspaceRoot, runtimeDir,
      codexHome: path.join(root, 'codex-home'), pythonPath: path.join(root, 'python'),
      codexCliPath: path.join(root, 'codex'),
      missionScriptPath: path.join(repoRoot, 'scripts', 'tools', 'rh_mission.py'),
      projectId: 'project.rh', missionId: 'mission.rh', pollIntervalMs: 2000,
      permissionProfileId: 'rh-host-boundary.1', trustedMcpServerIds: [], trustedAppIds: [],
    },
  }
}

function envelope(data: JsonObject): JsonObject {
  return {
    schema_version: 'tool_result.v1', tool_id: 'tool.mathematical_research.rh_mission',
    status: 'ok', verb: 'host-bridge', summary: 'ok', data, warnings: [], errors: [],
  }
}

function writeResponse(args: readonly string[], value: JsonObject): void {
  const responsePath = args[args.indexOf('--response') + 1]
  assert.equal(typeof responsePath, 'string')
  fs.writeFileSync(responsePath!, JSON.stringify(value), { encoding: 'utf8', flag: 'wx', mode: 0o600 })
}

function readRequest(args: readonly string[]): JsonObject {
  const requestPath = args[args.indexOf('--request') + 1]
  assert.equal(typeof requestPath, 'string')
  return JSON.parse(fs.readFileSync(requestPath!, 'utf8')) as JsonObject
}

function asynchronousRecoveryFixture(onWorkerStart?: (options: BridgeCommandOptions) => void) {
  const local = fixture()
  const bridge = new PythonMissionBridge(local.config)
  let settleTerminal!: (result: BridgeCommandResult) => void
  const terminal = new Promise<BridgeCommandResult>((resolve) => { settleTerminal = resolve })
  const acquired = {
    operation_id: RECOVERY_REQUEST.operation_id, status: 'acquired',
    recovery_cut: { ...RECOVERY_CUT, project_commit: 18, root_digest: '5'.repeat(64) },
  }
  const state = {
    starts: 0, stops: 0, closes: 0, responsePath: '',
    commandOptions: null as BridgeCommandOptions | null,
  }
  const access = bridge as unknown as {
    worker: {
      start(requestPath: string, responsePath: string, options: BridgeCommandOptions, allowEarlyResponse?: boolean,
        progress?: (value: CheckpointSourceProgress) => void, admit?: () => void): Promise<{
          response: Promise<{ kind: 'response' }>; terminal: Promise<BridgeCommandResult>
        }>
      stopOutstanding(): Promise<void>
      close(): Promise<void>
    }
    activeInvocations: Set<unknown>
  }
  // Substitute only worker I/O. The production invocation, acquisition parsing,
  // retained lifetime, finalizer file validation, cancellation and close paths
  // are exercised. Actual process signals/source copying belong to staging.
  access.worker = {
    async start(requestPath, responsePath, options, allowEarlyResponse, _progress, admit) {
      state.starts += 1
      state.commandOptions = options
      onWorkerStart?.(options)
      state.responsePath = responsePath
      assert.equal(allowEarlyResponse, true)
      admit?.()
      const request = JSON.parse(fs.readFileSync(requestPath, 'utf8')) as JsonObject
      assert.equal(request.action, 'prepare_recovery_source')
      assert.deepEqual(request.payload, { request: RECOVERY_REQUEST })
      fs.writeFileSync(responsePath, JSON.stringify(envelope(acquired)), { encoding: 'utf8', flag: 'wx', mode: 0o600 })
      return { response: Promise.resolve({ kind: 'response' }), terminal }
    },
    async stopOutstanding() { state.stops += 1 },
    async close() { state.closes += 1 },
  }
  return {
    ...local, bridge, access, state, acquired,
    complete(result: JsonObject) {
      assert.notEqual(state.responsePath, '')
      fs.writeFileSync(`${state.responsePath}.finalizer`, JSON.stringify(envelope(result)), { encoding: 'utf8', flag: 'wx', mode: 0o600 })
      settleTerminal(SUCCESS)
    },
    releaseTerminal() { settleTerminal(SUCCESS) },
  }
}

test('runtime writer admission is a private empty-payload Host action and preserves owner failures without replay', async () => {
  const local = fixture()
  const calls: JsonObject[] = []
  const admitted = { status: 'admitted', mission_id: 'mission.rh', writer_epoch: 2,
    writer_owner: 'mission-runtime:mission.rh', writer_creation_basis: 'same-principal-continuation',
    project_commit: 7, current_root_digest: 'a'.repeat(64), canonical_authority_digest: 'b'.repeat(64) }
  const ownerErrors = [{ code: 'workspace_error', owner_error_type: 'StaleWriterError', message: 'owner rejected admission' }]
  const bridge = new PythonMissionBridge(local.config, async (_executable, args) => {
    calls.push(readRequest(args))
    writeResponse(args, calls.length === 1 ? envelope(admitted) : {
      ...envelope({}), status: 'error', errors: ownerErrors,
    })
    return { ...SUCCESS, exitCode: calls.length === 1 ? 0 : 2 }
  })
  try {
    assert.deepEqual(await bridge.admitParticipantRuntime(), admitted)
    await assert.rejects(bridge.admitParticipantRuntime(), error => {
      assert.ok(error instanceof MissionBridgeError)
      assert.deepEqual(error.ownerErrors, ownerErrors)
      return true
    })
    assert.equal(calls.length, 2)
    for (const call of calls) {
      assert.equal(call.action, 'admit_participant_runtime')
      assert.deepEqual(call.payload, {})
      assert.deepEqual(call.binding, { project_id: 'project.rh', mission_id: 'mission.rh' })
    }
  } finally { await bridge.close(); fs.rmSync(local.root, { recursive: true, force: true }) }
})

test('explicit end-stage writer admission transmits the observed result without changing failures into retries', async () => {
  const local = fixture()
  const calls: JsonObject[] = []
  const expected = { closeout: true as const, admitted_result_digest: 'c'.repeat(64) }
  const reply = { status: 'admitted', mission_id: 'mission.rh', runtime_kind: 'terminal_custody', admitted_result_digest: expected.admitted_result_digest }
  const bridge = new PythonMissionBridge(local.config, async (_executable, args) => {
    calls.push(readRequest(args))
    writeResponse(args, envelope(reply))
    return SUCCESS
  })
  try {
    assert.deepEqual(await bridge.admitParticipantRuntime(undefined, expected), reply)
    assert.equal(calls.length, 1)
    assert.equal(calls[0]!.action, 'admit_participant_runtime')
    assert.deepEqual(calls[0]!.payload, expected)
    assert.deepEqual(calls[0]!.binding, { project_id: 'project.rh', mission_id: 'mission.rh' })
  } finally { await bridge.close(); fs.rmSync(local.root, { recursive: true, force: true }) }
})

test('participant bridge preserves scientific requests and sends only the authenticated execution binding', async () => {
  const local = fixture()
  const calls: JsonObject[] = []
  const requestPaths: string[] = []
  // Transport fixtures deliberately do not claim mathematical or domain validation.
  const ownerData = { exact: 'owner result', limitation: 'conditional scientific interpretation' }
  const bridge = new PythonMissionBridge(local.config, async (_executable, args) => {
    calls.push(readRequest(args))
    requestPaths.push(args[args.indexOf('--request') + 1]!)
    writeResponse(args, envelope(ownerData))
    return SUCCESS
  })
  const semantic = { schema_version: 'mathematical_research.mission_semantic_request.v1', operation: 'orient', input: {} }
  const research = { mode: 'usage' }
  const observation = { source: 'native', text: 'Useful material with an unresolved hypothesis.' }
  const query = { cursor_mac_key: 'ab'.repeat(32) }
  try {
    assert.deepEqual(await bridge.participantOrientation(PARTICIPANT), ownerData)
    assert.deepEqual(await bridge.executeParticipantSemanticOperation(semantic, PARTICIPANT, undefined, query, undefined, undefined, 'scientific.original'), ownerData)
    assert.deepEqual(await bridge.executeParticipantSemanticOperation(semantic, PARTICIPANT), ownerData)
    assert.deepEqual(await bridge.executeParticipantResearchRead(research, PARTICIPANT, undefined, query), ownerData)
    assert.deepEqual(await bridge.captureParticipantMaterialObservation(observation, PARTICIPANT), ownerData)
    assert.deepEqual(calls.map((call) => ({ action: call.action, payload: call.payload })), [
      { action: 'participant_orientation', payload: { binding: WIRE_PARTICIPANT } },
      { action: 'execute_participant_semantic_operation', payload: { request: semantic, binding: WIRE_PARTICIPANT, participant_query_context: query, operation_id: 'scientific.original' } },
      { action: 'execute_participant_semantic_operation', payload: { request: semantic, binding: WIRE_PARTICIPANT } },
      { action: 'execute_participant_research_read', payload: { request: research, binding: WIRE_PARTICIPANT, participant_query_context: query } },
      { action: 'capture_participant_material_observation', payload: { observation, binding: WIRE_PARTICIPANT } },
    ])
    for (const call of calls) {
      assert.deepEqual(call.binding, { project_id: 'project.rh', mission_id: 'mission.rh' })
      assert.equal(call.schema_version, 'mathematical_research.mission_host_bridge_request.v1')
      assert.deepEqual(Object.keys(call).sort(), ['action', 'binding', 'include_owner_failure_diagnostic', 'payload', 'schema_version'])
      assert.equal(call.include_owner_failure_diagnostic, true)
      assert.equal(Object.hasOwn(call.payload as JsonObject, 'include_owner_failure_diagnostic'), false)
    }
    assert.equal(new Set(requestPaths).size, calls.length)
    assert.equal(JSON.stringify(semantic).includes(query.cursor_mac_key), false)
    assert.equal(JSON.stringify(ownerData).includes(query.cursor_mac_key), false)
  } finally {
    await bridge.close()
    fs.rmSync(local.root, { recursive: true, force: true })
  }
})

test('participant research timing is a private opt-in and observer faults do not replay or change reads', async () => {
  const local = fixture()
  const research = { mode: 'retrieve', selection: { mode: 'inventory' } }
  const query = { cursor_mac_key: 'ab'.repeat(32) }
  const scientific = { result: 'unchanged owner projection' }
  const timings = { semantic_dispatch: { calls: 1, failed_calls: 0,
    wall_inclusive_seconds: 1.5, cpu_inclusive_seconds: 0.25 } }
  const observed: unknown[] = []
  let calls = 0
  const bridge = new PythonMissionBridge(local.config, async (_executable, args) => {
    const input = readRequest(args)
    calls++
    assert.equal(input.action, 'execute_participant_research_read')
    assert.equal(input.include_owner_stage_timings, true)
    assert.equal(input.include_owner_failure_diagnostic, true)
    assert.deepEqual(input.payload, { request: research, binding: WIRE_PARTICIPANT, participant_query_context: query })
    writeResponse(args, { ...envelope(scientific), owner_stage_timings: calls === 2 ? { unexpected: 'ignored' } : timings })
    return SUCCESS
  })
  try {
    for (let i = 0; i < 3; i++) {
      assert.deepEqual(await bridge.executeParticipantResearchRead(research, PARTICIPANT, undefined, query, undefined,
        value => { observed.push(value); if (i === 2) throw new Error('diagnostic unavailable') }), scientific)
    }
    assert.equal(calls, 3)
    assert.deepEqual(observed, [timings, timings])
  } finally { await bridge.close(); fs.rmSync(local.root, { recursive: true, force: true }) }
})

test('native work rejects unknown labels and non-counts without losing owner timing or changing science', async () => {
  // Exercise every label selected by this release's actual owner. A missing
  // Host label otherwise silently discards the entire successful snapshot.
  const ownerRoot = path.resolve(path.dirname(fileURLToPath(import.meta.url)), '../../../../..')
  const paired = JSON.parse(execFileSync(resolvePythonExecutable(ownerRoot), ['-IB', '-c', [
    'import json, runpy, sys',
    'owner = runpy.run_path(sys.argv[1])',
    'project = owner["native_work_projection"]',
    'counters = {key: i for i, key in enumerate(sorted(owner["_NATIVE_COUNTERS"]))}',
    'value = project(dict(apply_calls=2, successful_finalizations=2, stats_snapshots=2, observation_errors=0,',
    '    at_connection_close=1, staged=0, connection_in_transaction=0, counters=counters))',
    'assert value and value["counters"] == counters and project(value) == value',
    'print(json.dumps(value))',
  ].join('\n'), path.join(ownerRoot, 'systems/mathematical_research/packages/research_core/research_core/operation_timing.py')],
  { encoding: 'utf8', cwd: ownerRoot })) as JsonObject
  const local = fixture()
  const query = { cursor_mac_key: 'ab'.repeat(32) }
  const scientific = { result: 'unchanged' }
  const timings = { native_apply: { calls: 1, failed_calls: 0,
    wall_inclusive_seconds: 1.5, cpu_inclusive_seconds: 0.25 } }
  const state = { apply_calls: 1, successful_finalizations: 1, stats_snapshots: 1, observation_errors: 0 }
  const valid = { ...state, at_connection_close: 1, staged: 0, connection_in_transaction: 0,
    counters: { ordinary_current_bloom_probes: 22, save_apply_events_wall_ns: 100, page_loads: 14,
      temporal_catalogue_page_loads: 2, temporal_catalogue_page_bytes_loaded: 2100,
      temporal_predecessor_segments: 3, temporal_predecessor_both: 5, temporal_overlay_probes: 8,
      temporal_overlay_values: 1, temporal_overlay_tombstones: 2, temporal_overlay_wall_ns: 1934,
      temporal_resolution_page_loads: 10, temporal_resolution_page_bytes_loaded: 3000,
      temporal_frozen_lookups: 4, temporal_frozen_opens: 2, temporal_frozen_body_loads: 9,
      temporal_frozen_node_cache_hits: 7, temporal_ordered_page_reads: 3 } }
  const failedSnapshot = { ...state, observation_errors: 1 }
  const accepted = [valid, failedSnapshot, paired]
  const samples = [...accepted, { ...valid, private_owner: 10 }, { ...valid, counters: { private_owner: 21 } },
    { ...valid, at_connection_close: 0 }, { ...valid, observation_errors: 1 }, { ...valid, stats_snapshots: 2 },
    { ...paired, staged: 1 }, { ...paired, connection_in_transaction: 1 },
    { ...paired, successful_finalizations: 1 }, { ...paired, stats_snapshots: 3 },
    ...[Number.MAX_SAFE_INTEGER + 1, 1.25, -1, false, 'PRIVATE'].map(page_loads => ({ ...valid, counters: { page_loads } }))]
  const observed: unknown[] = []
  let calls = 0
  const bridge = new PythonMissionBridge(local.config, async (_executable, args) => {
    writeResponse(args, { ...envelope(scientific), owner_stage_timings: timings, owner_native_work: samples[calls++] })
    return SUCCESS
  })
  try {
    for (let i = 0; i < samples.length; i++) {
      const result = await bridge.executeParticipantResearchRead({ mode: 'retrieve', selection: { mode: 'inventory' } },
        PARTICIPANT, undefined, query, undefined, (stage, work) => observed.push({ stage, work }))
      assert.deepEqual(result, scientific)
    }
    assert.equal(calls, samples.length)
    assert.deepEqual(observed, samples.map((sample, i) => ({ stage: timings, work: i < accepted.length ? sample : undefined })))
  } finally { await bridge.close(); fs.rmSync(local.root, { recursive: true, force: true }) }
})

test('organization participant and private Host routes remain explicit and cannot combine identities', async () => {
  const local = fixture()
  const calls: JsonObject[] = []
  const bridge = new PythonMissionBridge(local.config, async (_executable, args) => {
    calls.push(readRequest(args))
    writeResponse(args, envelope({ status: 'completed', changes: [] }))
    return SUCCESS
  })
  try {
    await bridge.readOrganization({ mode: 'list', kind: 'investigation', after: ['investigation', 'investigation.previous'], page_size: 12 }, PARTICIPANT)
    await bridge.readOrganization({ mode: 'usage' }, PARTICIPANT)
    await bridge.readOrganization({ mode: 'inspect', participant_id: 'participant.other' }, PARTICIPANT)
    await bridge.readOrganization({ mode: 'read', kind: 'mission', id: 'mission.rh', revision: 1 })
    await bridge.executeOrganizationOperation(ORGANIZATION_REQUEST, PARTICIPANT)
    await bridge.executeOrganizationOperation({ ...ORGANIZATION_REQUEST, operation_id: 'operation.host-original' }, undefined, true)
    assert.deepEqual(calls.map((call) => ({ action: call.action, payload: call.payload })), [
      { action: 'read_organization', payload: { request: { mode: 'list', kind: 'investigation', after: ['investigation', 'investigation.previous'], page_size: 12 }, binding: WIRE_PARTICIPANT } },
      { action: 'read_organization', payload: { request: { mode: 'usage' }, binding: WIRE_PARTICIPANT } },
      { action: 'read_organization', payload: { request: { mode: 'inspect', participant_id: 'participant.other' }, binding: WIRE_PARTICIPANT } },
      { action: 'read_organization', payload: { request: { mode: 'read', kind: 'mission', id: 'mission.rh', revision: 1 } } },
      { action: 'execute_organization_operation', payload: { request: ORGANIZATION_REQUEST, binding: WIRE_PARTICIPANT, host_action: false } },
      { action: 'execute_organization_operation', payload: { request: { ...ORGANIZATION_REQUEST, operation_id: 'operation.host-original' }, host_action: true } },
    ])
    assert.throws(() => bridge.executeOrganizationOperation(ORGANIZATION_REQUEST), /either participant authority or the private Host route/)
    assert.throws(() => bridge.executeOrganizationOperation(ORGANIZATION_REQUEST, PARTICIPANT, true), /either participant authority or the private Host route/)
    assert.equal(calls.length, 6)
  } finally {
    await bridge.close()
    fs.rmSync(local.root, { recursive: true, force: true })
  }
})

test('Mission execution read exposes only validated private contention evidence and a busy mutation is never replayed', async t => {
  const local = fixture()
  t.after(() => fs.rmSync(local.root, { recursive: true, force: true }))
  const calls: JsonObject[] = []
  const busy = { stage: 'owner_open', sqlite_errorcode: 517, sqlite_errorname: 'SQLITE_BUSY_SNAPSHOT' }
  let diagnostic: JsonObject = busy
  const bridge = new PythonMissionBridge(local.config, async (_executable, args) => {
    calls.push(readRequest(args))
    writeResponse(args, { ...envelope({}), status: 'error',
      errors: [{ code: 'mission_operation_unavailable', message: 'fixture owner detail' }],
      owner_failure_diagnostic: diagnostic })
    return { ...SUCCESS, exitCode: 1 }
  })
  try {
    await assert.rejects(bridge.readOrganization({ mode: 'mission_execution' }), (error: unknown) => {
      assert.ok(error instanceof MissionBridgeError)
      assert.deepEqual(error.commandDiagnostic, { action: 'read_organization', mode: 'mission_execution', owner_failure_diagnostic: busy })
      assert.doesNotMatch(JSON.stringify(error), /sqlite_error|owner_open/)
      return true
    })
    assert.equal(calls[0]!.include_owner_failure_diagnostic, true)
    assert.deepEqual(calls[0]!.payload, { request: { mode: 'mission_execution' } })
    diagnostic = { ...busy, sqlite_errorcode: 6 }
    await assert.rejects(bridge.readOrganization({ mode: 'mission_execution' }), (error: unknown) => {
      assert.ok(error instanceof MissionBridgeError)
      assert.equal(error.commandDiagnostic?.owner_failure_diagnostic ?? null, null)
      return true
    })
    diagnostic = busy
    await assert.rejects(bridge.executeOrganizationOperation(ORGANIZATION_REQUEST, PARTICIPANT), MissionBridgeError)
    assert.throws(() => bridge.executeOrganizationOperation(ORGANIZATION_REQUEST, PARTICIPANT), /already been invoked/)
    assert.deepEqual(calls.map(call => call.action), ['read_organization', 'read_organization', 'execute_organization_operation'])
  } finally { await bridge.close() }
})

test('original organization recovery, preflight and execution control carry their exact distinct requests', async () => {
  const local = fixture()
  const calls: JsonObject[] = []
  const bridge = new PythonMissionBridge(local.config, async (_executable, args) => {
    calls.push(readRequest(args))
    writeResponse(args, envelope({ status: 'fixture_transport_only' }))
    return SUCCESS
  })
  try {
    await bridge.readOrganization({ mode: 'original_operation', id: ORGANIZATION_REQUEST.operation_id })
    await bridge.readOrganization({ mode: 'mission_execution' })
    await bridge.readOrganization({ mode: 'prepare_operation', request: ORGANIZATION_REQUEST }, PARTICIPANT)
    for (const action of ['poll', 'write', 'interrupt', 'terminate', 'readOperation'] as const) {
      await bridge.readOrganization({ mode: 'authorize_execution_control', id: 'execution.other', action }, PARTICIPANT)
    }
    assert.deepEqual(calls.map((call) => ({ action: call.action, payload: call.payload })), [
      { action: 'read_organization', payload: { request: { mode: 'original_operation', id: ORGANIZATION_REQUEST.operation_id } } },
      { action: 'read_organization', payload: { request: { mode: 'mission_execution' } } },
      { action: 'read_organization', payload: { request: { mode: 'prepare_operation', request: ORGANIZATION_REQUEST }, binding: WIRE_PARTICIPANT } },
      ...['poll', 'write', 'interrupt', 'terminate', 'readOperation'].map((action) => ({
        action: 'read_organization', payload: { request: { mode: 'authorize_execution_control', id: 'execution.other', action }, binding: WIRE_PARTICIPANT },
      })),
    ])
  } finally {
    await bridge.close()
    fs.rmSync(local.root, { recursive: true, force: true })
  }
})

test('calculation material read preserves exact references, identities and requested text without scientific promotion', async () => {
  const local = fixture()
  const calls: JsonObject[] = []
  const materials = [
    { reference: 'capture-artifact:retained-capture#0', identity: `sha256:${'b'.repeat(64)}` },
    { reference: 'capture-artifact:retained-capture#1', identity: `sha256:${'c'.repeat(64)}`, include_text: true },
  ]
  const result = {
    materials: [
      { reference: materials[0]!.reference, requested_identity: materials[0]!.identity, state: 'identity_mismatch', actual_identity: `sha256:${'d'.repeat(64)}` },
      { reference: materials[1]!.reference, requested_identity: materials[1]!.identity, state: 'bound', text: 'Retained input; assumptions remain explicit.' },
    ],
    claim_scope: 'Exact retained artifact identity and custody; not execution use or scientific suitability.',
  }
  const bridge = new PythonMissionBridge(local.config, async (_executable, args) => {
    calls.push(readRequest(args))
    writeResponse(args, envelope(result))
    return SUCCESS
  })
  try {
    assert.deepEqual(await bridge.readOrganization({ mode: 'calculation_materials', materials }, PARTICIPANT), result)
    assert.deepEqual(calls.map((call) => ({ action: call.action, payload: call.payload })), [{
      action: 'read_organization',
      payload: { request: { mode: 'calculation_materials', materials }, binding: WIRE_PARTICIPANT },
    }])
  } finally {
    await bridge.close()
    fs.rmSync(local.root, { recursive: true, force: true })
  }
})

test('participant binding and private cursor context reject authority injection before invocation', async () => {
  const local = fixture()
  let invocations = 0
  const runner: BridgeCommandRunner = async () => {
    invocations += 1
    throw new Error('Invalid binding reached the owner process')
  }
  const bridge = new PythonMissionBridge(local.config, runner)
  try {
    const invalidBindings = [
      { ...PARTICIPANT, role: 'role1' },
      { ...PARTICIPANT, executiveEpochId: 'epoch.previous' },
      { ...PARTICIPANT, authority: { currentHolder: true } },
      { ...PARTICIPANT, nativeThreadId: '' },
      { ...PARTICIPANT, executionId: ' execution.a.1' },
      { participantId: PARTICIPANT.participantId, nativeThreadId: PARTICIPANT.nativeThreadId },
      WIRE_PARTICIPANT,
    ]
    for (const binding of invalidBindings) {
      assert.throws(() => bridge.participantOrientation(binding as ParticipantBinding), /invalid closed shape/)
    }
    for (const context of [
      { cursor_mac_key: 'ab'.repeat(32), role: 'role1' },
      { cursor_mac_key: 'AB'.repeat(32) }, { cursor_mac_key: '' },
    ]) {
      assert.throws(() => bridge.executeParticipantResearchRead({ mode: 'usage' }, PARTICIPANT, undefined, context), /signing context is invalid/)
    }
    assert.equal(invocations, 0)
  } finally {
    await bridge.close()
    fs.rmSync(local.root, { recursive: true, force: true })
  }
})

test('lost organization reply is never retried and successor reads the original operation without rewriting authorship', async () => {
  const local = fixture()
  const calls: JsonObject[] = []
  const successor: ParticipantBinding = { participantId: 'participant.executive-b', executionId: 'execution.b.1', nativeThreadId: 'thread.b.1' }
  const original = { status: 'completed', operation_id: ORGANIZATION_REQUEST.operation_id, author: WIRE_PARTICIPANT, changes: [] }
  const bridge = new PythonMissionBridge(local.config, async (_executable, args) => {
    const request = readRequest(args)
    calls.push(request)
    if (request.action === 'execute_organization_operation') {
      // The effect is deliberately unknown: a missing response is not a failed
      // computation and must not cause a second execute invocation.
      return { ...SUCCESS, exitCode: 1, stderr: 'response unavailable after owner execution' }
    }
    writeResponse(args, envelope(original))
    return SUCCESS
  })
  try {
    await assert.rejects(bridge.executeOrganizationOperation(ORGANIZATION_REQUEST, PARTICIPANT), MissionBridgeError)
    assert.equal(calls.length, 1)
    assert.deepEqual(await bridge.originalParticipantOperation(ORGANIZATION_REQUEST.operation_id, successor), original)
    assert.deepEqual(calls.map((call) => call.action), ['execute_organization_operation', 'original_participant_operation'])
    assert.deepEqual(calls[1]!.payload, {
      operation_id: ORGANIZATION_REQUEST.operation_id,
      binding: { participant_id: successor.participantId, execution_id: successor.executionId, native_thread_id: successor.nativeThreadId },
    })
    assert.deepEqual((calls[0]!.payload as JsonObject).request, ORGANIZATION_REQUEST)
    assert.deepEqual(original.author, WIRE_PARTICIPANT)
  } finally {
    await bridge.close()
    fs.rmSync(local.root, { recursive: true, force: true })
  }
})

test('participant owner rejection remains rejection with one execution and no authority fallback', async () => {
  const local = fixture()
  const calls: JsonObject[] = []
  const bridge = new PythonMissionBridge(local.config, async (_executable, args) => {
    calls.push(readRequest(args))
    writeResponse(args, {
      ...envelope({}), status: 'error',
      errors: [{ code: 'participant_execution_changed', message: 'Execution ceased to be current before commit.' }],
    })
    return { ...SUCCESS, exitCode: 1 }
  })
  try {
    await assert.rejects(bridge.executeParticipantSemanticOperation({ operation: 'record_context', input: {} }, PARTICIPANT), (error: unknown) => {
      assert.ok(error instanceof MissionBridgeError)
      assert.equal(JSON.stringify(error.ownerErrors).includes('participant_execution_changed'), true)
      return true
    })
    assert.equal(calls.length, 1)
    assert.equal(calls[0]!.action, 'execute_participant_semantic_operation')
    assert.deepEqual((calls[0]!.payload as JsonObject).binding, WIRE_PARTICIPANT)
  } finally {
    await bridge.close()
    fs.rmSync(local.root, { recursive: true, force: true })
  }
})

test('formal participant bridge carries the exact grant separately from the authenticated current execution', async () => {
  const local = fixture()
  const calls: JsonObject[] = []
  const bridge = new PythonMissionBridge(local.config, async (_executable, args) => {
    calls.push(readRequest(args))
    writeResponse(args, envelope({ status: 'fixture_transport_only' }))
    return SUCCESS
  })
  const request = { case_id: 'case.exact', target_revision: 2 }
  const open = {
    candidate_ref: { id: 'candidate:derived-lemma', revision: 3, payload_sha256: 'c'.repeat(64) },
    intermediate: {
      claim_id: 'claim.derived-lemma', expected_head: null,
      dependencies: [{ family: 'claims', identity: 'claim.C-20', revision: 0, payload_sha256: 'e'.repeat(64) }],
      change_basis: 'Add the scoped lemma independently reviewed against its source.',
    },
  }
  const grant = { grant_id: 'grant.exact', case_id: 'case.exact', participant_id: PARTICIPANT.participantId }
  const attempt = { selected_bet_sha256: 'b'.repeat(64), correction_basis: null }
  try {
    await bridge.issueParticipantFormalGrant(request, PARTICIPANT)
    await bridge.issueParticipantFormalGrant(request, PARTICIPANT, undefined, grant)
    await bridge.executeParticipantFormal(request, grant, PARTICIPANT, undefined, 'formal.original')
    await bridge.openParticipantAdmissionCase(open, PARTICIPANT, undefined, 'admission.original')
    await bridge.executeParticipantFormalAttempt(attempt, PARTICIPANT, undefined, 'formal-attempt.original')
    assert.deepEqual(calls.map((call) => ({ action: call.action, payload: call.payload })), [
      { action: 'issue_participant_formal_grant', payload: { request, binding: WIRE_PARTICIPANT } },
      { action: 'issue_participant_formal_grant', payload: { request, binding: WIRE_PARTICIPANT, retained_grant: grant } },
      { action: 'execute_participant_formal', payload: { request, grant, binding: WIRE_PARTICIPANT, operation_id: 'formal.original' } },
      { action: 'open_participant_admission_case', payload: { request: open, binding: WIRE_PARTICIPANT, operation_id: 'admission.original' } },
      { action: 'execute_participant_formal_attempt', payload: {
        request: attempt, binding: WIRE_PARTICIPANT, operation_id: 'formal-attempt.original',
        runtime: {
          release_root: local.config.repoRoot, release_commit: local.config.releaseSha,
          state_root: path.join(local.config.runtimeDir, 'formal-attempt'),
          codex_executable: local.config.codexCliPath, codex_home: local.config.codexHome,
          outer_containment_id: local.config.permissionProfileId,
          trusted_mcp_server_ids: [...local.config.trustedMcpServerIds],
          trusted_app_ids: [...local.config.trustedAppIds],
          polling_cadence_seconds: local.config.pollIntervalMs / 1000,
        },
      } },
    ])
    assert.equal(Object.hasOwn(request, 'operation_id'), false)
    assert.equal(Object.hasOwn(grant, 'operation_id'), false)
    assert.equal(Object.hasOwn(attempt, 'operation_id'), false)
    for (const invalid of ['', ' ', null, 7, false, {}, []]) {
      const operationId = invalid as unknown as string
      assert.throws(() => bridge.executeParticipantFormal(request, grant, PARTICIPANT, undefined, operationId), /exact nonempty string/)
      assert.throws(() => bridge.openParticipantAdmissionCase(request, PARTICIPANT, undefined, operationId), /exact nonempty string/)
      assert.throws(() => bridge.executeParticipantFormalAttempt(attempt, PARTICIPANT, undefined, operationId), /exact nonempty string/)
    }
    assert.equal(calls.length, 5, 'invalid operation identities must not reach the owner process')
    for (const call of calls) {
      assert.equal(Object.hasOwn(call.payload as JsonObject, 'executive_epoch_id'), false)
      assert.equal(Object.hasOwn(call.payload as JsonObject, 'host_action'), false)
    }
  } finally {
    await bridge.close()
    fs.rmSync(local.root, { recursive: true, force: true })
  }
})

test('independent recovery source transports exact bindings and distinguishes direct terminal outcomes', async () => {
  for (const status of ['published', 'source_available', 'no_newer_cut', 'safe_skip', 'unsafe_failure']) {
    const local = fixture()
    const calls: JsonObject[] = []
    const terminal = {
      operation_id: RECOVERY_REQUEST.operation_id, status,
      // protected_cut describes existing protection. A new source can protect
      // a later cut while remaining bound to this exact workspace and operation.
      recovery_cut: status === 'published'
        ? { ...RECOVERY_CUT, project_commit: 18, root_digest: '5'.repeat(64) }
        : RECOVERY_CUT,
      ...(status === 'published' || status === 'source_available' ? { source_binding: { source_id: 'source.exact' } } : {}),
      ...(status === 'safe_skip' || status === 'unsafe_failure' ? { failure: { code: 'fixture_source_condition' } } : {}),
    }
    let finalizerNotifications = 0
    const request = {
      ...RECOVERY_REQUEST,
      protected_position: {
        project_commit: RECOVERY_CUT.project_commit, root_digest: RECOVERY_CUT.root_digest,
        source_root_identity: RECOVERY_CUT.source_root_identity,
      },
    }
    const bridge = new PythonMissionBridge(local.config, async (_executable, args) => {
      calls.push(readRequest(args))
      writeResponse(args, envelope(terminal))
      return SUCCESS
    })
    try {
      assert.deepEqual(await bridge.prepareRecoverySource(request, undefined, {
        finalizer: () => { finalizerNotifications += 1 },
      }), terminal)
      assert.equal(calls.length, 1)
      assert.equal(calls[0]!.action, 'prepare_recovery_source')
      assert.deepEqual(calls[0]!.payload, { request })
      assert.deepEqual(calls[0]!.binding, { project_id: 'project.rh', mission_id: 'mission.rh' })
      assert.equal(finalizerNotifications, 0, 'a direct terminal is not an uncollected asynchronous finalizer')
      if (status === 'unsafe_failure') {
        assert.throws(() => bridge.assertHealthy(), /safe continuation/)
      } else {
        assert.doesNotThrow(() => bridge.assertHealthy())
      }
    } finally {
      try {
        if (status === 'unsafe_failure') await assert.rejects(bridge.close(), /safe continuation/)
        else await bridge.close()
      } finally {
        fs.rmSync(local.root, { recursive: true, force: true })
      }
    }
  }
})

test('recovery source rejects mismatched terminal operation or workspace and never replays it', async () => {
  const valid = {
    operation_id: RECOVERY_REQUEST.operation_id, status: 'published', recovery_cut: RECOVERY_CUT,
    source_binding: { source_id: 'source.exact' },
  }
  const invalidResults = [
    { ...valid, operation_id: 'recovery.other' },
    { ...valid, recovery_cut: { ...RECOVERY_CUT, source_root_identity: '4'.repeat(64) } },
    { ...valid, recovery_cut: { ...RECOVERY_CUT, root_digest: 'invalid' } },
    { ...valid, recovery_cut: { ...RECOVERY_CUT, project_commit: -1 } },
    { ...valid, recovery_cut: { ...RECOVERY_CUT, executive_epoch_id: 'epoch.previous' } },
    { ...valid, checkpoint_id: 'checkpoint.unrelated' },
    { ...valid, status: 'acquired' },
    { ...valid, source_binding: null },
  ]
  for (const terminal of invalidResults) {
    const local = fixture()
    let invocations = 0
    const bridge = new PythonMissionBridge(local.config, async (_executable, args) => {
      invocations += 1
      writeResponse(args, envelope(terminal))
      return SUCCESS
    })
    try {
      await assert.rejects(bridge.prepareRecoverySource(RECOVERY_REQUEST), /Recovery source|Published recovery source/)
      assert.equal(invocations, 1)
    } finally {
      await bridge.close()
      fs.rmSync(local.root, { recursive: true, force: true })
    }
  }
})

test('recovery source binding mismatch and pre-acquisition owner rejection cannot become successful publication', async () => {
  const local = fixture()
  const calls: JsonObject[] = []
  const bridge = new PythonMissionBridge(local.config, async (_executable, args) => {
    calls.push(readRequest(args))
    writeResponse(args, {
      ...envelope({}), status: 'error',
      errors: [{ code: 'recovery_source_binding_changed', message: 'Selected release changed before acquisition.' }],
    })
    return { ...SUCCESS, exitCode: 1 }
  })
  try {
    assert.throws(() => bridge.prepareRecoverySource({ ...RECOVERY_REQUEST, mission_id: 'mission.other' }), /selected Host binding/)
    assert.throws(() => bridge.prepareRecoverySource({ ...RECOVERY_REQUEST, expected_release_sha: 'b'.repeat(40) }), /selected Host binding/)
    assert.equal(calls.length, 0)
    await assert.rejects(bridge.prepareRecoverySource(RECOVERY_REQUEST), (error: unknown) => {
      assert.ok(error instanceof MissionBridgeError)
      assert.equal(JSON.stringify(error.ownerErrors).includes('recovery_source_binding_changed'), true)
      return true
    })
    assert.equal(calls.length, 1)
    assert.equal(calls[0]!.action, 'prepare_recovery_source')
  } finally {
    await bridge.close()
    fs.rmSync(local.root, { recursive: true, force: true })
  }
})

test('acquired recovery source returns before publication, survives ordinary cancellation, and close collects its terminal', async () => {
  const local = asynchronousRecoveryFixture()
  const observations: RecoverySourceFinalizerObservation[] = []
  const caller = new AbortController()
  let closeSettled = false
  try {
    assert.deepEqual(await local.bridge.prepareRecoverySource(RECOVERY_REQUEST, caller.signal, {
      finalizer: (value) => { observations.push(value) },
    }), local.acquired)
    assert.equal(local.access.activeInvocations.size, 1)
    assert.equal(observations.length, 0)
    caller.abort('ordinary caller cancellation')
    await local.bridge.cancelOutstanding('operator_stop')
    assert.equal(local.state.commandOptions?.signal.aborted, false)
    assert.equal(local.state.commandOptions?.forceSignal.aborted, false)
    assert.equal(local.state.starts, 1)
    assert.equal(observations.length, 0)

    const closed = local.bridge.close()
    void closed.then(() => { closeSettled = true }, () => { closeSettled = true })
    await new Promise<void>((resolve) => setImmediate(resolve))
    assert.equal(closeSettled, false)
    assert.equal(local.state.closes, 0)
    const published = {
      operation_id: RECOVERY_REQUEST.operation_id, status: 'published',
      recovery_cut: local.acquired.recovery_cut, source_binding: { source_id: 'source.exact' },
    }
    local.complete(published)
    await closed
    assert.equal(closeSettled, true)
    assert.equal(local.state.closes, 1)
    assert.equal(local.access.activeInvocations.size, 0)
    assert.equal(observations.length, 1)
    assert.deepEqual(observations[0]!.result, published)
    assert.equal(observations[0]!.continuationSafety, 'safe')
    assert.equal(observations[0]!.error, null)
    assert.equal(observations[0]!.process.exitCode, 0)
    assert.deepEqual(fs.readdirSync(local.config.runtimeDir), [])
  } finally {
    local.releaseTerminal()
    await local.bridge.close().catch(() => undefined)
    fs.rmSync(local.root, { recursive: true, force: true })
  }
})

test('update preemption signals only after source acquisition and collects the original safe skip', async () => {
  for (const preemptWhileAcquiring of [true, false]) {
    const update = new AbortController()
    const local = asynchronousRecoveryFixture(options => {
      if (preemptWhileAcquiring) update.abort()
      assert.equal(options.signal.aborted, false, 'acquisition still owns the writer')
    })
    let record!: (value: RecoverySourceFinalizerObservation) => void
    const finalizer = new Promise<RecoverySourceFinalizerObservation>(resolve => { record = resolve })
    try {
      assert.deepEqual(await local.bridge.prepareRecoverySource(RECOVERY_REQUEST, undefined, {
        updatePreemption: update.signal, finalizer: record,
      }), local.acquired)
      if (!preemptWhileAcquiring) {
        assert.equal(local.state.commandOptions?.signal.aborted, false)
        update.abort()
      }
      assert.equal(local.state.commandOptions?.signal.aborted, true)
      assert.equal(local.state.commandOptions?.forceSignal.aborted, false)
      const result = { operation_id: RECOVERY_REQUEST.operation_id, status: 'safe_skip',
        recovery_cut: local.acquired.recovery_cut, failure: { code: 'checkpoint_source_cancelled' } }
      local.complete(result)
      const observation = await finalizer
      assert.equal(observation.continuationSafety, 'safe')
      assert.deepEqual(observation.result, result)
      assert.equal(observation.process.exitCode, 0)
    } finally {
      local.releaseTerminal()
      await local.bridge.close()
      fs.rmSync(local.root, { recursive: true, force: true })
    }
  }
})

test('a finalizer changing its acquired cut is unverified and fences further effects without repeating source preparation', async () => {
  const local = asynchronousRecoveryFixture()
  let observed!: (value: RecoverySourceFinalizerObservation) => void
  const finalization = new Promise<RecoverySourceFinalizerObservation>((resolve) => { observed = resolve })
  try {
    assert.deepEqual(await local.bridge.prepareRecoverySource(RECOVERY_REQUEST, undefined, {
      finalizer: observed,
    }), local.acquired)
    local.complete({
      operation_id: RECOVERY_REQUEST.operation_id, status: 'published',
      recovery_cut: { ...local.acquired.recovery_cut, root_digest: '6'.repeat(64) },
      source_binding: { source_id: 'source.changed' },
    })
    const observation = await finalization
    assert.equal(observation.continuationSafety, 'unverified')
    assert.match(observation.error?.message ?? '', /changed its acquired cut/)
    assert.throws(() => local.bridge.assertHealthy(), /changed its acquired cut/)
    await assert.rejects(local.bridge.executeOrganizationOperation(ORGANIZATION_REQUEST, PARTICIPANT), /changed its acquired cut/)
    assert.equal(local.state.starts, 1)
    await assert.rejects(local.bridge.close(), /changed its acquired cut/)
  } finally {
    local.releaseTerminal()
    await local.bridge.close().catch(() => undefined)
    fs.rmSync(local.root, { recursive: true, force: true })
  }
})

test('only safe original-source reconciliation clears its failure; reading the same safe result does not', async () => {
  for (const safeStatus of ['published', 'source_available', 'no_newer_cut', 'safe_skip']) {
    const local = fixture()
    const calls: JsonObject[] = []
    const unsafe = {
      operation_id: RECOVERY_REQUEST.operation_id, status: 'unsafe_failure', recovery_cut: RECOVERY_CUT,
      failure: { code: 'fixture_continuation_unverified' },
    }
    const safe = {
      operation_id: RECOVERY_REQUEST.operation_id, status: safeStatus, recovery_cut: RECOVERY_CUT,
      ...(safeStatus === 'published' || safeStatus === 'source_available' ? { source_binding: { source_id: 'source.exact' } } : {}),
    }
    const bridge = new PythonMissionBridge(local.config, async (_executable, args) => {
      const request = readRequest(args)
      calls.push(request)
      assert.deepEqual(request.payload, { request: RECOVERY_REQUEST })
      const response = request.action === 'prepare_recovery_source' ? unsafe : safe
      assert.ok(['prepare_recovery_source', 'read_recovery_source', 'reconcile_recovery_source'].includes(String(request.action)))
      writeResponse(args, envelope(response))
      return SUCCESS
    })
    try {
      assert.deepEqual(await bridge.prepareRecoverySource(RECOVERY_REQUEST), unsafe)
      assert.throws(() => bridge.assertHealthy(), /safe continuation/)
      assert.deepEqual(await bridge.readRecoverySource(RECOVERY_REQUEST), safe)
      assert.throws(() => bridge.assertHealthy(), /safe continuation/, 'readback alone does not establish source reconciliation')
      assert.deepEqual(await bridge.reconcileRecoverySource(RECOVERY_REQUEST), safe)
      assert.doesNotThrow(() => bridge.assertHealthy())
      assert.deepEqual(calls.map((call) => call.action), [
        'prepare_recovery_source', 'read_recovery_source', 'reconcile_recovery_source',
      ])
      await bridge.close()
    } finally {
      await bridge.close().catch(() => undefined)
      fs.rmSync(local.root, { recursive: true, force: true })
    }
  }
})

test('pending, unsafe or mismatched reconciliation cannot clear the original source failure', async () => {
  const local = fixture()
  const unsafe = {
    operation_id: RECOVERY_REQUEST.operation_id, status: 'unsafe_failure', recovery_cut: RECOVERY_CUT,
    failure: { code: 'fixture_continuation_unverified' },
  }
  const responses: JsonObject[] = [
    { operation_id: RECOVERY_REQUEST.operation_id, status: 'outcome_unresolved', phase: 'admitted', recovery_cut: RECOVERY_CUT },
    { operation_id: RECOVERY_REQUEST.operation_id, status: 'outcome_unresolved', phase: 'acquired', recovery_cut: RECOVERY_CUT },
    unsafe,
    { operation_id: 'recovery.other', status: 'safe_skip', recovery_cut: RECOVERY_CUT },
    { operation_id: RECOVERY_REQUEST.operation_id, status: 'safe_skip', recovery_cut: { ...RECOVERY_CUT, source_root_identity: '4'.repeat(64) } },
  ]
  const calls: JsonObject[] = []
  const bridge = new PythonMissionBridge(local.config, async (_executable, args) => {
    const request = readRequest(args)
    calls.push(request)
    assert.deepEqual(request.payload, { request: RECOVERY_REQUEST })
    if (request.action === 'prepare_recovery_source') writeResponse(args, envelope(unsafe))
    else {
      assert.equal(request.action, 'reconcile_recovery_source')
      const response = responses.shift()
      assert.ok(response)
      writeResponse(args, envelope(response))
    }
    return SUCCESS
  })
  const access = bridge as unknown as { recoverySourceFailures: Map<string, Error> }
  try {
    await bridge.prepareRecoverySource(RECOVERY_REQUEST)
    const originalFailure = access.recoverySourceFailures.get(RECOVERY_REQUEST.operation_id)
    assert.ok(originalFailure)
    for (const status of ['outcome_unresolved', 'outcome_unresolved', 'unsafe_failure']) {
      assert.equal((await bridge.reconcileRecoverySource(RECOVERY_REQUEST)).status, status)
      assert.equal(access.recoverySourceFailures.get(RECOVERY_REQUEST.operation_id), originalFailure)
      assert.throws(() => bridge.assertHealthy(), (error: unknown) => error === originalFailure)
    }
    for (let count = 0; count < 2; count += 1) {
      await assert.rejects(bridge.reconcileRecoverySource(RECOVERY_REQUEST), /Recovery source/)
      assert.equal(access.recoverySourceFailures.get(RECOVERY_REQUEST.operation_id), originalFailure)
    }
    assert.equal(responses.length, 0)
    assert.deepEqual(calls.map((call) => call.action), [
      'prepare_recovery_source', ...Array(5).fill('reconcile_recovery_source'),
    ])
  } finally {
    await bridge.close().catch(() => undefined)
    fs.rmSync(local.root, { recursive: true, force: true })
  }
})

test('safe reconciliation clears only the matching source failure while unrelated failures retain their authority', async () => {
  const local = fixture()
  const calls: JsonObject[] = []
  const bridge = new PythonMissionBridge(local.config, async (_executable, args) => {
    const request = readRequest(args)
    calls.push(request)
    assert.equal(request.action, 'reconcile_recovery_source')
    assert.deepEqual(request.payload, { request: RECOVERY_REQUEST })
    writeResponse(args, envelope({
      operation_id: RECOVERY_REQUEST.operation_id, status: 'safe_skip', recovery_cut: RECOVERY_CUT,
    }))
    return SUCCESS
  })
  const access = bridge as unknown as {
    recoverySourceFailures: Map<string, Error>
    nonSourceBackgroundFailure: Error | null
  }
  const sameSource = new Error('same operation has an unverified source outcome')
  const otherSource = new Error('another operation remains unsafe')
  const nonSource = new Error('an unrelated checkpoint or observation failure remains')
  // Seed independent retained failures to isolate the clearing boundary; the
  // public acquisition/finalizer tests exercise how source failures are latched.
  access.recoverySourceFailures.set(RECOVERY_REQUEST.operation_id, sameSource)
  access.recoverySourceFailures.set('recovery.other', otherSource)
  access.nonSourceBackgroundFailure = nonSource
  try {
    assert.equal((await bridge.reconcileRecoverySource(RECOVERY_REQUEST)).status, 'safe_skip')
    assert.equal(access.recoverySourceFailures.has(RECOVERY_REQUEST.operation_id), false)
    assert.equal(access.recoverySourceFailures.get('recovery.other'), otherSource)
    assert.equal(access.nonSourceBackgroundFailure, nonSource)
    assert.throws(() => bridge.assertHealthy(), (error: unknown) => error === nonSource)
    await assert.rejects(bridge.executeOrganizationOperation(ORGANIZATION_REQUEST, PARTICIPANT), (error: unknown) => error === nonSource)
    assert.equal(calls.length, 1)
  } finally {
    await bridge.close().catch(() => undefined)
    fs.rmSync(local.root, { recursive: true, force: true })
  }
})

test('original organization settlement stays unknown while pending and records a collected rejection without permitting redispatch', async () => {
  const local = fixture()
  let announceDispatch!: () => void
  const dispatched = new Promise<void>((resolve) => { announceDispatch = resolve })
  let finish!: (result: BridgeCommandResult) => void
  const terminal = new Promise<BridgeCommandResult>((resolve) => { finish = resolve })
  const calls: JsonObject[] = []
  const bridge = new PythonMissionBridge(local.config, async (_executable, args) => {
    calls.push(readRequest(args))
    writeResponse(args, {
      ...envelope({}), status: 'error',
      errors: [{ code: 'participant_execution_changed', message: 'The original execution is no longer current.' }],
    })
    announceDispatch()
    return terminal
  })
  let settled: Promise<void> | undefined
  try {
    const absent = await bridge.originalOrganizationInvocation(ORGANIZATION_REQUEST.operation_id)
    assert.equal(absent.state, 'unknown')
    assert.equal(absent.evidence.reason, 'original_invocation_not_retained_in_this_bridge')
    assert.equal(Object.hasOwn(absent.evidence, 'request_sha256'), false)

    settled = assert.rejects(bridge.executeOrganizationOperation(ORGANIZATION_REQUEST, PARTICIPANT), MissionBridgeError)
    await dispatched
    const pending = await bridge.originalOrganizationInvocation(ORGANIZATION_REQUEST.operation_id)
    assert.equal(pending.state, 'unknown')
    assert.equal(pending.evidence.invocation_settled, false)
    assert.equal((pending.evidence.dispatch as JsonObject).transport, 'command_runner')
    assert.equal(pending.evidence.terminal, null)
    assert.equal(pending.evidence.same_instance_redispatch_excluded, true)
    const { createHash } = await import('node:crypto')
    assert.equal(pending.evidence.request_sha256, createHash('sha256').update(JSON.stringify(calls[0]!.payload)).digest('hex'))
    assert.equal(pending.evidence.operation_id, ORGANIZATION_REQUEST.operation_id)
    assert.equal(pending.evidence.host_pid, process.pid)
    assert.equal(pending.evidence.mission_id, local.config.missionId)
    assert.equal(pending.evidence.release_sha, local.config.releaseSha)
    assert.equal(Object.hasOwn(pending.evidence, 'request'), false)
    assert.throws(() => bridge.executeOrganizationOperation(ORGANIZATION_REQUEST, PARTICIPANT), /already been invoked/)
    assert.throws(() => bridge.executeOrganizationOperation({ ...ORGANIZATION_REQUEST, input: { changed: true } }, PARTICIPANT), /already been invoked/)

    finish({ ...SUCCESS, exitCode: 1 })
    await settled
    const reaped = await bridge.originalOrganizationInvocation(ORGANIZATION_REQUEST.operation_id)
    assert.equal(reaped.state, 'reaped', 'a collected process rejection is distinct from a successful operation')
    assert.equal(reaped.evidence.invocation_settled, true)
    assert.deepEqual(reaped.evidence.terminal, { exit_code: 1, termination_signal: null })
    assert.equal(reaped.evidence.request_sha256, pending.evidence.request_sha256)
    assert.equal(reaped.evidence.bridge_instance_id, pending.evidence.bridge_instance_id)
    assert.throws(() => bridge.executeOrganizationOperation(ORGANIZATION_REQUEST, PARTICIPANT), /already been invoked/)
    assert.throws(() => bridge.executeOrganizationOperation({ ...ORGANIZATION_REQUEST, operation: 'another_operation' }, PARTICIPANT), /already been invoked/)
    assert.equal(calls.length, 1)

    const successorBridge = new PythonMissionBridge(local.config, async () => { throw new Error('Readback must not dispatch') })
    try {
      const unretained = await successorBridge.originalOrganizationInvocation(ORGANIZATION_REQUEST.operation_id)
      assert.equal(unretained.state, 'unknown')
      assert.equal(unretained.evidence.reason, 'original_invocation_not_retained_in_this_bridge')
      assert.notEqual(unretained.evidence.bridge_instance_id, reaped.evidence.bridge_instance_id)
    } finally {
      await successorBridge.close()
    }
  } finally {
    finish({ ...SUCCESS, exitCode: 1 })
    await settled
    await bridge.close()
    fs.rmSync(local.root, { recursive: true, force: true })
  }
})

test('original organization calls rejected before dispatch retain never-dispatched evidence and still exclude duplicate IDs', async () => {
  for (const failure of ['already_aborted', 'request_write_failed'] as const) {
    const local = fixture()
    let dispatches = 0
    const writerFailure = new Error('request could not be durably written')
    const bridge = new PythonMissionBridge(local.config, async () => {
      dispatches += 1
      throw new Error('A pre-dispatch failure reached the runner')
    }, failure === 'request_write_failed' ? async () => { throw writerFailure } : undefined)
    const caller = new AbortController()
    if (failure === 'already_aborted') caller.abort('operator_stop')
    try {
      await assert.rejects(bridge.executeOrganizationOperation(ORGANIZATION_REQUEST, PARTICIPANT, false, caller.signal))
      const original = await bridge.originalOrganizationInvocation(ORGANIZATION_REQUEST.operation_id)
      assert.equal(original.state, 'never_dispatched')
      assert.equal(original.evidence.invocation_settled, true)
      assert.equal(original.evidence.dispatch, null)
      assert.equal(original.evidence.terminal, null)
      assert.equal(original.evidence.same_instance_redispatch_excluded, true)
      assert.throws(() => bridge.executeOrganizationOperation(ORGANIZATION_REQUEST, PARTICIPANT), /already been invoked/)
      assert.equal(dispatches, 0)
    } finally {
      await bridge.close()
      fs.rmSync(local.root, { recursive: true, force: true })
    }
  }
})

test('organization settlement distinguishes runner loss from a collected terminal whose owner response is missing', async () => {
  for (const outcome of ['runner_rejected', 'missing_response', 'invalid_terminal'] as const) {
    const local = fixture()
    let dispatches = 0
    const bridge = new PythonMissionBridge(local.config, async () => {
      dispatches += 1
      if (outcome === 'runner_rejected') throw new Error('Transport ended without an observed child terminal')
      // No response file: process disposition cannot stand in for Core outcome.
      return outcome === 'missing_response' ? SUCCESS : { ...SUCCESS, exitCode: null }
    })
    try {
      await assert.rejects(bridge.executeOrganizationOperation(ORGANIZATION_REQUEST, PARTICIPANT))
      const original = await bridge.originalOrganizationInvocation(ORGANIZATION_REQUEST.operation_id)
      assert.equal(original.state, outcome === 'missing_response' ? 'reaped' : 'unknown')
      assert.equal(original.evidence.invocation_settled, true)
      assert.equal((original.evidence.dispatch as JsonObject).transport, 'command_runner')
      assert.deepEqual(original.evidence.terminal, outcome === 'missing_response' ? { exit_code: 0, termination_signal: null } : null)
      assert.throws(() => bridge.executeOrganizationOperation(ORGANIZATION_REQUEST, PARTICIPANT), /already been invoked/)
      assert.equal(dispatches, 1)
    } finally {
      await bridge.close()
      fs.rmSync(local.root, { recursive: true, force: true })
    }
  }
})

const EXECUTION_REPORT: OrganizationOperationRequest = {
  operation_id: 'operation.private-report', operation: 'report_execution',
  input: { ...WIRE_PARTICIPANT, execution_state: 'running' },
}

test('an identical private report recovers a settled no-effect attempt once after source reconciliation', async () => {
  for (const firstAttempt of ['source_fenced', 'terminal_without_effect'] as const) {
    const local = fixture()
    let pausedAtRead!: () => void
    let releaseRead!: () => void
    const reading = new Promise<void>(resolve => { pausedAtRead = resolve })
    const permitted = new Promise<void>(resolve => { releaseRead = resolve })
    let dispatches = 0
    let effects = 0
    let originalReads = 0
    const receipt = { status: 'completed', operation_id: EXECUTION_REPORT.operation_id,
      operation: 'report_execution', changes: [], result: { participant_id: PARTICIPANT.participantId, execution_state: 'running' } }
    const bridge = new PythonMissionBridge(local.config, async (_executable, args) => {
      const call = readRequest(args)
      if (call.action === 'prepare_recovery_source' || call.action === 'reconcile_recovery_source') {
        assert.deepEqual(call.payload, { request: RECOVERY_REQUEST })
        writeResponse(args, envelope({ operation_id: RECOVERY_REQUEST.operation_id, recovery_cut: RECOVERY_CUT,
          status: call.action === 'prepare_recovery_source' ? 'unsafe_failure' : 'safe_skip' }))
      } else if (call.action === 'read_organization') {
        assert.deepEqual(call.payload, { request: { mode: 'original_operation', id: EXECUTION_REPORT.operation_id } })
        originalReads++
        pausedAtRead()
        await permitted
        writeResponse(args, envelope({ mission_id: local.config.missionId, operation_id: EXECUTION_REPORT.operation_id,
          state: effects === 0 ? 'no_committed_effects' : 'organization_operation_recorded' }))
      } else {
        assert.equal(call.action, 'execute_organization_operation')
        assert.deepEqual(call.payload, { request: EXECUTION_REPORT, host_action: true })
        dispatches++
        if (firstAttempt === 'terminal_without_effect' && dispatches === 1) return { ...SUCCESS, exitCode: 1 }
        effects++
        writeResponse(args, envelope(receipt))
      }
      return SUCCESS
    })
    const report = () => bridge.executeOrganizationOperation(EXECUTION_REPORT, undefined, true)
    try {
      if (firstAttempt === 'source_fenced') await bridge.prepareRecoverySource(RECOVERY_REQUEST)
      await assert.rejects(report())
      assert.equal(dispatches, firstAttempt === 'source_fenced' ? 0 : 1)
      assert.equal(effects, 0)
      if (firstAttempt === 'source_fenced') {
        await bridge.reconcileRecoverySource(RECOVERY_REQUEST)
        bridge.assertHealthy()
      }
      assert.throws(() => bridge.executeOrganizationOperation({ ...EXECUTION_REPORT,
        input: { ...EXECUTION_REPORT.input, execution_state: 'suspended' } }, undefined, true), /already been invoked/)
      assert.throws(() => bridge.executeOrganizationOperation(EXECUTION_REPORT, PARTICIPANT), /already been invoked/)
      const retry = report()
      await reading
      assert.throws(report, /already been invoked/, 'a second waiter cannot race the original Core read')
      releaseRead()
      assert.deepEqual(await retry, receipt)
      assert.equal(originalReads, 1)
      await assert.rejects(report(), /matching verified absence/)
      assert.equal(originalReads, 2)
      assert.equal(effects, 1)
      assert.equal(dispatches, firstAttempt === 'source_fenced' ? 1 : 2)
    } finally {
      releaseRead()
      await bridge.close().catch(() => undefined)
      fs.rmSync(local.root, { recursive: true, force: true })
    }
  }
})

test('a missing or mismatched Core read and an uncollected Host report dispatch cannot authorize a retry', async () => {
  const local = fixture()
  let dispatches = 0
  let reads = 0
  const exact = { mission_id: local.config.missionId, operation_id: EXECUTION_REPORT.operation_id, state: 'no_committed_effects' }
  const replies = [{ ...exact, state: 'unknown' }, { ...exact, mission_id: 'other' },
    { ...exact, operation_id: 'other' }, exact]
  const bridge = new PythonMissionBridge(local.config, async (_executable, args) => {
    const call = readRequest(args)
    if (call.action === 'read_organization') {
      const result = replies[reads++]
      assert.ok(result)
      writeResponse(args, envelope(result))
      return SUCCESS
    }
    assert.equal(call.action, 'execute_organization_operation')
    dispatches++
    throw new Error('original child terminal was not collected')
  })
  const report = () => bridge.executeOrganizationOperation(EXECUTION_REPORT, undefined, true)
  try {
    const aborted = new AbortController()
    aborted.abort()
    await assert.rejects(bridge.executeOrganizationOperation(EXECUTION_REPORT, undefined, true, aborted.signal))
    for (let index = 0; index < 3; index++) {
      await assert.rejects(report(), /matching verified absence/)
      assert.equal(dispatches, 0)
    }
    await assert.rejects(report(), /original child terminal was not collected/)
    assert.throws(report, /already been invoked/)
    assert.deepEqual([reads, dispatches], [4, 1])
  } finally {
    await bridge.close().catch(() => undefined)
    fs.rmSync(local.root, { recursive: true, force: true })
  }
})

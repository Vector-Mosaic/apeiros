import assert from 'node:assert/strict'
import fs from 'node:fs'
import os from 'node:os'
import path from 'node:path'
import test from 'node:test'
import { fileURLToPath } from 'node:url'
import { readReleaseModelRuntimeProfile, RH_PROJECT_ID } from './config.js'
import { participantResearchReadCorrection } from './mission-host.js'
import { fixtureBridgePython, initializeParticipantWorkspace, resolvePythonExecutable } from './participant-bridge.fixture.js'

import {
  CheckpointCommittedSourceHandoffBridgeError,
  CheckpointDispositionUnverifiedBridgeError,
  MissionBridgeCancelledError,
  MissionBridgeError,
  PythonMissionBridge,
  defaultCommandRunner,
  type BridgeCommandRunner,
  type JsonObject,
  type MissionAuthorizationCut,
  type MissionBridgeConfig,
  type OwnerFailureDiagnosticObserver,
  type OwnerOperationStageTimings,
} from './mission-bridge.js'

const TEST_AUTHORIZATION_CUT: MissionAuthorizationCut = {
  project_commit: 7,
  current_root_digest: '1'.repeat(64),
  transition_head_digest: '2'.repeat(64),
  canonical_authority_digest: '3'.repeat(64),
}

const SOURCE_REPO_ROOT = path.resolve(
  path.dirname(fileURLToPath(import.meta.url)),
  '../../../../..',
)

function ownerEnvelope(
  data: Record<string, unknown>,
  warnings: readonly unknown[] = [],
): Record<string, unknown> {
  return {
    schema_version: 'tool_result.v1',
    tool_id: 'tool.mathematical_research.rh_mission',
    status: 'ok',
    verb: 'host-bridge',
    summary: 'ok',
    data,
    warnings: [...warnings],
    errors: [],
  }
}

function writeResponse(args: readonly string[], value: unknown): void {
  const responsePath = args[args.indexOf('--response') + 1]
  assert.equal(typeof responsePath, 'string')
  fs.writeFileSync(responsePath!, JSON.stringify(value), { encoding: 'utf8', flag: 'wx', mode: 0o600 })
}

function bridgeFixture(prefix: string): { root: string; config: MissionBridgeConfig } {
  const root = fs.mkdtempSync(path.join(os.tmpdir(), prefix))
  const runtimeDir = path.join(root, 'runtime')
  const repoRoot = path.join(root, 'release')
  const missionWorkspaceRoot = path.join(root, 'workspace')
  fs.mkdirSync(runtimeDir)
  fs.mkdirSync(repoRoot)
  fs.mkdirSync(missionWorkspaceRoot)
  return {
    root,
    config: {
      repoRoot,
      releaseSha: 'a'.repeat(40),
      missionWorkspaceRoot,
      runtimeDir,
      codexHome: path.join(root, 'codex-home'),
      pythonPath: path.join(root, 'python'),
      codexCliPath: path.join(root, 'codex'),
      missionScriptPath: path.join(repoRoot, 'scripts', 'tools', 'rh_mission.py'),
      projectId: 'project.rh',
      missionId: 'mission.rh',
      pollIntervalMs: 2000,
      permissionProfileId: 'rh-host-boundary.1',
      trustedMcpServerIds: [],
      trustedAppIds: [],
    },
  }
}

test('Python bridge preflights through the pure owner route and keeps diagnostics out of scientific results', async () => {
  const fixture = bridgeFixture('rh-mission-bridge-preflight-')
  const actions: string[] = []
  const scientific = { schema_version: 'fixture.semantic', exact: 'unchanged mathematical bytes' }
  const timings = { semantic_dispatch: { calls: 1, failed_calls: 0,
    wall_inclusive_seconds: 2.5, cpu_inclusive_seconds: 1.75 },
    ...Object.fromEntries([
      'research_snapshot', 'read_authority', 'read_selection', 'read_records',
      'read_discovery', 'read_history', 'read_navigation', 'read_search',
      'index_event_preimages', 'index_page_pack', 'index_page_persist', 'index_lifetime_edges',
      'native_apply', 'native_finalize', 'native_read',
      'checkpoint_source_handoff', 'checkpoint_source_copy',
      'checkpoint_source_readback', 'checkpoint_source_verify',
    ].map((stage) => [stage, { calls: 2, failed_calls: 0,
      wall_inclusive_seconds: 0.125, cpu_inclusive_seconds: 0.1 }])) }
  let diagnostic: unknown = timings
  let ownerFailed = false
  const timingRequests: boolean[] = []
  const preflightPayloads: unknown[] = []
  const bridge = new PythonMissionBridge(fixture.config, async (_executable, args) => {
    const input = JSON.parse(fs.readFileSync(args[args.indexOf('--request') + 1]!, 'utf8'))
    actions.push(input.action)
    if (input.action === 'validate_semantic_request') preflightPayloads.push(input.payload)
    assert.deepEqual(Object.keys(input).sort(), ['action', 'binding',
      ...(input.action === 'validate_semantic_request' ? ['include_owner_failure_diagnostic'] : []),
      ...(Object.hasOwn(input, 'include_owner_stage_timings') ? ['include_owner_stage_timings'] : []),
      'payload', 'schema_version'])
    if (input.action === 'validate_semantic_request') assert.equal(input.include_owner_failure_diagnostic, true)
    if (Object.hasOwn(input, 'include_owner_stage_timings')) assert.equal(input.include_owner_stage_timings, true)
    timingRequests.push(input.include_owner_stage_timings === true)
    assert.equal(Object.hasOwn(input.payload, 'include_owner_stage_timings'), false)
    const data = input.action === 'validate_semantic_request' ? { valid: true } : scientific
    writeResponse(args, { ...ownerEnvelope(data),
      ...(input.include_owner_stage_timings ? { owner_stage_timings: diagnostic } : {}),
      ...(ownerFailed ? { status: 'error', errors: [{ code: 'fixture_owner_failure', message: 'Owner failure unchanged.' }] } : {}) })
    return { exitCode: ownerFailed ? 1 : 0, terminationSignal: null, stdout: '', stderr: '', stderrTruncated: false }
  })
  try {
    const request = { operation: 'record_context', input: {} }
    await bridge.validateSemanticRequest(request)
    await bridge.validateSemanticRequest(request, undefined, true)
    assert.deepEqual(preflightPayloads, [{ request }, { request, participant: true }])
    const observed: unknown[] = []
    const binding = { rootThreadId: 'root', executiveEpochId: 'epoch' }
    assert.deepEqual(await bridge.executeSemanticOperation({}, binding), scientific)
    assert.deepEqual(timingRequests, [false, false, false])
    assert.deepEqual(await bridge.executeSemanticOperation({}, binding, undefined, undefined, undefined,
      (value) => { observed.push(value) }), scientific)
    assert.equal(timingRequests.at(-1), true)
    assert.deepEqual([...observed], [timings])
    for (const invalid of [
      { arbitrary_scientific_text: 'must not pass as diagnostics' },
      { ...timings, read_unlisted: { ...timings.semantic_dispatch } },
      { ...timings, checkpoint_source_unlisted: { ...timings.semantic_dispatch } },
      { ...timings, checkpoint_source_verify: { ...timings.semantic_dispatch, failed_calls: 2 } },
      { semantic_dispatch: { ...timings.semantic_dispatch, calls: '1' } },
      { semantic_dispatch: { ...timings.semantic_dispatch, calls: 0 } },
      { semantic_dispatch: { ...timings.semantic_dispatch, failed_calls: 2 } },
      { semantic_dispatch: { ...timings.semantic_dispatch, wall_inclusive_seconds: -1 } },
      { semantic_dispatch: { ...timings.semantic_dispatch, cpu_inclusive_seconds: null } },
      { semantic_dispatch: { ...timings.semantic_dispatch, arbitrary: 'source text' } },
    ]) {
      diagnostic = invalid
      assert.deepEqual(await bridge.executeSemanticOperation({}, binding, undefined, undefined, undefined,
        (value) => { observed.push(value) }), scientific)
      assert.deepEqual([...observed], [timings])
    }
    diagnostic = timings
    assert.deepEqual(await bridge.executeSemanticOperation({}, binding, undefined, undefined, undefined,
      () => { throw new Error('observation unavailable') }), scientific)
    assert.deepEqual(await bridge.captureNativeMaterialObservation({}, binding, undefined,
      (value) => { observed.push(value) }), scientific)
    assert.equal(timingRequests.at(-1), true)
    assert.deepEqual([...observed], [timings, timings])
    ownerFailed = true
    await assert.rejects(bridge.executeSemanticOperation({}, binding),
      (error: unknown) => error instanceof MissionBridgeError && error.exitCode === 1 &&
        error.ownerErrors.some((item) => (item as JsonObject).code === 'fixture_owner_failure'))
    assert.equal(timingRequests.at(-1), false)
    await assert.rejects(bridge.executeSemanticOperation({}, binding, undefined, undefined, undefined,
      (value) => { observed.push(value) }),
      (error: unknown) => error instanceof MissionBridgeError && error.exitCode === 1 &&
        error.ownerErrors.some((item) => (item as JsonObject).code === 'fixture_owner_failure'))
    assert.equal(timingRequests.at(-1), true)
    assert.deepEqual([...observed], [timings, timings, timings])
    assert.equal(actions[0], 'validate_semantic_request')
  } finally { fs.rmSync(fixture.root, { recursive: true, force: true }) }
})

test('Python bridge keeps closed BUSY diagnostics private and preserves read rejection on observer failure', async () => {
  const fixture = bridgeFixture('rh-mission-bridge-busy-diagnostic-')
  const ownerErrors = [{ code: 'mission_owner_unavailable', message: 'Owner unavailable.' }]
  let diagnostic: unknown = { stage: 'owner_open', sqlite_errorcode: 517, sqlite_errorname: 'SQLITE_BUSY_SNAPSHOT' }
  let ownerFailed = true
  const observed: unknown[] = []
  const requests: JsonObject[] = []
  const bridge = new PythonMissionBridge(fixture.config, async (_executable, args) => {
    const request = JSON.parse(fs.readFileSync(args[args.indexOf('--request') + 1]!, 'utf8'))
    requests.push(request)
    assert.equal(Object.hasOwn(request.payload, 'include_owner_failure_diagnostic'), false)
    writeResponse(args, { ...ownerEnvelope({ exact: 'unchanged' }),
      ...(ownerFailed ? { status: 'error', errors: ownerErrors } : {}),
      owner_failure_diagnostic: diagnostic })
    return { exitCode: ownerFailed ? 2 : 0, terminationSignal: null, stdout: '', stderr: '', stderrTruncated: false }
  })
  const binding = { rootThreadId: 'root', executiveEpochId: 'epoch' }
  const read = (observer?: OwnerFailureDiagnosticObserver) => bridge.executeSemanticOperation(
    { operation: 'retrieve', input: { mode: 'history_read' } }, binding,
    undefined, undefined, undefined, undefined, observer)
  const unchangedRejection = (error: unknown): boolean => {
    assert.ok(error instanceof MissionBridgeError)
    assert.equal(error.exitCode, 2)
    assert.deepEqual(error.ownerErrors, ownerErrors)
    assert.deepEqual(error.processDiagnostic, { exitCode: 2, terminationSignal: null,
      stderrTail: '', stderrTruncated: false, responseError: null })
    assert.equal(Object.hasOwn(error, 'owner_failure_diagnostic'), false)
    assert.doesNotMatch(JSON.stringify(error), /sqlite_error|owner_open|owner_execution/)
    return true
  }
  try {
    await assert.rejects(read(), unchangedRejection)
    assert.equal(Object.hasOwn(requests.at(-1)!, 'include_owner_failure_diagnostic'), false)
    const observe: OwnerFailureDiagnosticObserver = (value) => { observed.push(value) }
    for (const value of [
      { stage: 'owner_open', sqlite_errorcode: 5, sqlite_errorname: 'SQLITE_BUSY' },
      { stage: 'host_binding', sqlite_errorcode: 261, sqlite_errorname: 'SQLITE_BUSY_RECOVERY' },
      { stage: 'owner_execution', sqlite_errorcode: 517, sqlite_errorname: 'SQLITE_BUSY_SNAPSHOT' },
      { stage: 'owner_execution', sqlite_errorcode: 773, sqlite_errorname: 'SQLITE_BUSY_TIMEOUT' },
      { stage: 'owner_open', sqlite_errorcode: 1029, sqlite_errorname: null },
      { stage: 'owner_open', sqlite_errorcode: 4294967301, sqlite_errorname: null },
      { stage: 'host_binding', sqlite_errorcode: 5, sqlite_errorname: null },
    ]) {
      diagnostic = value
      const before = observed.length
      await assert.rejects(read(observe), (error) => {
        assert.equal(observed.length, before + 1, 'private observation precedes public rejection')
        return unchangedRejection(error)
      })
      assert.deepEqual(observed.at(-1), value)
      assert.equal(requests.at(-1)!.include_owner_failure_diagnostic, true)
    }
    const validCount = observed.length
    for (const invalid of [
      null, [], {}, { stage: 'owner_open', sqlite_errorcode: 5 },
      { stage: ['owner_open'], sqlite_errorcode: 5, sqlite_errorname: null },
      { stage: 'sql_text', sqlite_errorcode: 5, sqlite_errorname: null },
      { stage: 'owner_open', sqlite_errorcode: 6, sqlite_errorname: null },
      { stage: 'owner_open', sqlite_errorcode: -251, sqlite_errorname: null },
      { stage: 'owner_open', sqlite_errorcode: 5.5, sqlite_errorname: null },
      { stage: 'owner_open', sqlite_errorcode: '5', sqlite_errorname: null },
      { stage: 'owner_open', sqlite_errorcode: Number.MAX_SAFE_INTEGER + 1, sqlite_errorname: null },
      { stage: 'owner_open', sqlite_errorcode: 5, sqlite_errorname: 'SQLITE_BUSY_SNAPSHOT' },
      { stage: 'owner_open', sqlite_errorcode: 1029, sqlite_errorname: 'SQLITE_BUSY' },
      { stage: 'owner_open', sqlite_errorcode: 5, sqlite_errorname: null, sql: 'private statement' },
    ]) {
      diagnostic = invalid
      await assert.rejects(read(observe), unchangedRejection)
      assert.equal(observed.length, validCount)
    }
    diagnostic = { stage: 'owner_open', sqlite_errorcode: 5, sqlite_errorname: 'SQLITE_BUSY' }
    await assert.rejects(read(() => { throw new Error('private observer unavailable') }), unchangedRejection)
    await assert.rejects(read(async () => { throw new Error('private async observer unavailable') }), unchangedRejection)
    await new Promise<void>((resolve) => setImmediate(resolve))
    await assert.rejects(bridge.executeResearchRead({}, { ...binding, callerThreadId: 'child',
      parentThreadId: 'root', depth: 1 }, undefined, { cursor_mac_key: 'a'.repeat(64) }, observe), unchangedRejection)
    await assert.rejects(bridge.captureNativeMaterialObservation({}, binding, undefined, undefined, observe), unchangedRejection)
    assert.equal(observed.length, validCount + 2)
    ownerFailed = false
    assert.deepEqual(await read(observe), { exact: 'unchanged' })
    assert.equal(observed.length, validCount + 2, 'a success cannot acquire an owner failure diagnostic')
  } finally { fs.rmSync(fixture.root, { recursive: true, force: true }) }
})

test('Python bridge reconciles only exact stale bridge files before its first invocation', async () => {
  const fixture = bridgeFixture('rh-mission-bridge-stale-files-')
  const staleRequestPath = path.join(
    fixture.config.runtimeDir,
    'mission-bridge-request.41.feedface-74cb-45cc-859a-c8216972b6de.json',
  )
  const staleResponsePath = path.join(
    fixture.config.runtimeDir,
    'mission-bridge-response.42.feedface-8613-4806-81ab-e7698286dd36.json',
  )
  const unrelatedPaths = [
    path.join(fixture.config.runtimeDir, 'mission-host-state.json'),
    path.join(
      fixture.config.runtimeDir,
      'mission-bridge-request.43.feedface-0b99-4ce2-8289-23101a0303e3.json.backup',
    ),
    path.join(
      fixture.config.runtimeDir,
      'mission-bridge-input.44.feedface-0573-473e-8471-54f7f4a7d6e5.json',
    ),
  ]
  fs.writeFileSync(staleRequestPath, 'full-server-grant')
  fs.writeFileSync(staleResponsePath, 'raw-untrusted-history')
  for (const unrelatedPath of unrelatedPaths) {
    fs.writeFileSync(unrelatedPath, 'preserve')
  }
  const linkedTarget = path.join(fixture.root, 'linked-runtime-target')
  const linkedBridgePath = path.join(
    fixture.config.runtimeDir,
    'mission-bridge-response.45.feedface-ab65-4451-8f7d-0786feb328cd.json',
  )
  fs.mkdirSync(linkedTarget)
  fs.writeFileSync(path.join(linkedTarget, 'sentinel.txt'), 'preserve')
  fs.symlinkSync(
    linkedTarget,
    linkedBridgePath,
    process.platform === 'win32' ? 'junction' : 'dir',
  )

  let invocationCount = 0
  let firstRequestPath: string | null = null
  let markFirstStarted!: () => void
  const firstStarted = new Promise<void>((resolve) => {
    markFirstStarted = resolve
  })
  let markSecondStarted!: () => void
  const secondStarted = new Promise<void>((resolve) => {
    markSecondStarted = resolve
  })
  let releaseFirst!: () => void
  const firstMayFinish = new Promise<void>((resolve) => {
    releaseFirst = resolve
  })
  const bridge = new PythonMissionBridge(fixture.config, async (_executable, args) => {
    invocationCount += 1
    const requestPath = args[args.indexOf('--request') + 1]
    assert.equal(typeof requestPath, 'string')
    assert.equal(fs.existsSync(staleRequestPath), false)
    assert.equal(fs.existsSync(staleResponsePath), false)
    for (const unrelatedPath of unrelatedPaths) {
      assert.equal(fs.readFileSync(unrelatedPath, 'utf8'), 'preserve')
    }
    assert.equal(fs.lstatSync(linkedBridgePath).isSymbolicLink(), true)
    assert.equal(fs.readFileSync(path.join(linkedTarget, 'sentinel.txt'), 'utf8'), 'preserve')
    if (invocationCount === 1) {
      firstRequestPath = requestPath!
      markFirstStarted()
      await firstMayFinish
    } else {
      markSecondStarted()
      assert.equal(firstRequestPath === null ? false : fs.existsSync(firstRequestPath), true)
    }
    writeResponse(args, ownerEnvelope({ accepted: true }))
    return {
      exitCode: 0,
      terminationSignal: null,
      stdout: '',
      stderr: '',
      stderrTruncated: false,
    }
  })

  const first = bridge.reconstruct()
  await firstStarted
  const second = bridge.authorizeExecutiveEpoch(TEST_AUTHORIZATION_CUT)
  await secondStarted
  releaseFirst()
  await Promise.all([first, second])

  assert.equal(invocationCount, 2)
  assert.equal(firstRequestPath === null ? false : fs.existsSync(firstRequestPath), false)
  assert.equal(fs.existsSync(staleRequestPath), false)
  assert.equal(fs.existsSync(staleResponsePath), false)
  for (const unrelatedPath of unrelatedPaths) {
    assert.equal(fs.readFileSync(unrelatedPath, 'utf8'), 'preserve')
  }
  assert.equal(fs.lstatSync(linkedBridgePath).isSymbolicLink(), true)
  assert.equal(fs.readFileSync(path.join(linkedTarget, 'sentinel.txt'), 'utf8'), 'preserve')
})

test('Python bridge cleans a partially created request when its request write rejects', async () => {
  const fixture = bridgeFixture('rh-mission-bridge-partial-request-')
  let failAfterCreate = true
  let createdRequestPath: string | null = null
  let commandRuns = 0
  const bridge = new PythonMissionBridge(
    fixture.config,
    async (_executable, args) => {
      commandRuns += 1
      writeResponse(args, ownerEnvelope({ accepted: true }))
      return {
        exitCode: 0,
        terminationSignal: null,
        stdout: '',
        stderr: '',
        stderrTruncated: false,
      }
    },
    async (filePath, encoded) => {
      await fs.promises.writeFile(filePath, encoded, {
        encoding: 'utf8',
        flag: 'wx',
        mode: 0o600,
      })
      if (failAfterCreate) {
        failAfterCreate = false
        createdRequestPath = filePath
        assert.equal(fs.existsSync(filePath), true)
        throw Object.assign(new Error('simulated partial request write failure'), { code: 'EIO' })
      }
    },
  )

  await assert.rejects(
    () => bridge.reconstruct(),
    /simulated partial request write failure/,
  )
  assert.notEqual(createdRequestPath, null)
  assert.equal(createdRequestPath === null ? true : fs.existsSync(createdRequestPath), false)
  assert.deepEqual(
    fs.readdirSync(fixture.config.runtimeDir).filter((name) => name.startsWith('mission-bridge-')),
    [],
  )
  assert.equal(commandRuns, 0)

  assert.deepEqual(await bridge.reconstruct(), { accepted: true })
  assert.equal(commandRuns, 1)
  assert.deepEqual(
    fs.readdirSync(fixture.config.runtimeDir).filter((name) => name.startsWith('mission-bridge-')),
    [],
  )
})

test('Python bridge preserves admitted guest closure without inheriting provider environment', async (t) => {
  const priorContext = process.env.VECTOR_MOSAIC_GUEST_LAUNCH_CONTEXT
  const priorInvocation = process.env.INVOCATION_ID
  const priorDiscovery = process.env.RH_RESEARCH_DISCOVERY_SOCKET
  const priorShared = process.env.RESEARCH_SHARED_LIBRARY_SOCKET
  process.env.VECTOR_MOSAIC_GUEST_LAUNCH_CONTEXT = 'fixture-owned-native-context'
  process.env.INVOCATION_ID = 'fixture-native-invocation'
  process.env.RH_RESEARCH_DISCOVERY_SOCKET = '/private-fixture/research.sock'
  process.env.RESEARCH_SHARED_LIBRARY_SOCKET = '/private-fixture/shared-literature.sock'
  t.after(() => {
    if (priorContext === undefined) delete process.env.VECTOR_MOSAIC_GUEST_LAUNCH_CONTEXT
    else process.env.VECTOR_MOSAIC_GUEST_LAUNCH_CONTEXT = priorContext
    if (priorInvocation === undefined) delete process.env.INVOCATION_ID
    else process.env.INVOCATION_ID = priorInvocation
    if (priorDiscovery === undefined) delete process.env.RH_RESEARCH_DISCOVERY_SOCKET
    else process.env.RH_RESEARCH_DISCOVERY_SOCKET = priorDiscovery
    if (priorShared === undefined) delete process.env.RESEARCH_SHARED_LIBRARY_SOCKET
    else process.env.RESEARCH_SHARED_LIBRARY_SOCKET = priorShared
  })
  const root = fs.mkdtempSync(path.join(os.tmpdir(), 'rh-mission-bridge-'))
  const runtimeDir = path.join(root, 'runtime')
  fs.mkdirSync(runtimeDir)
  const repoRoot = path.join(root, 'release')
  const workspaceRoot = path.join(root, 'workspace')
  fs.mkdirSync(repoRoot)
  fs.mkdirSync(workspaceRoot)
  const pythonPath = path.join(root, 'python')
  const codexCliPath = path.join(root, 'codex')
  const codexHome = path.join(root, 'codex-home')
  const missionScriptPath = path.join(repoRoot, 'scripts', 'tools', 'rh_mission.py')
  let capturedRequest: unknown

  const runner: BridgeCommandRunner = async (executable, args, options) => {
    assert.equal(executable, pythonPath)
    assert.equal(options.shell, false)
    assert.equal(options.cwd, repoRoot)
    assert.deepEqual(options.env, {
      PATH: '/usr/bin:/bin',
      PYTHONUTF8: '1',
      PYTHONDONTWRITEBYTECODE: '1',
      VECTOR_MOSAIC_GUEST_LAUNCH_CONTEXT: 'fixture-owned-native-context',
      INVOCATION_ID: 'fixture-native-invocation',
      RH_RESEARCH_DISCOVERY_SOCKET: '/private-fixture/research.sock',
      RESEARCH_SHARED_LIBRARY_SOCKET: '/private-fixture/shared-literature.sock',
    })
    assert.equal('CODEX_HOME' in options.env, false)
    assert.equal('HOME' in options.env, false)
    assert.equal('timeout' in options, false)
    assert.equal('maxBuffer' in options, false)
    assert.deepEqual(args.slice(0, 2), [missionScriptPath, 'host-bridge'])
    assert.equal(args.includes('usage'), false)
    assert.equal(args.includes('capabilities'), false)
    const requestPath = args[args.indexOf('--request') + 1]
    capturedRequest = JSON.parse(fs.readFileSync(requestPath, 'utf8'))
    writeResponse(args, ownerEnvelope({ accepted: true }))
    return {
      exitCode: 0,
      terminationSignal: null,
      stdout: '',
      stderr: '',
      stderrTruncated: false,
    }
  }

  const bridge = new PythonMissionBridge(
    {
      repoRoot,
      releaseSha: 'a'.repeat(40),
      missionWorkspaceRoot: workspaceRoot,
      runtimeDir,
      codexHome,
      pythonPath,
      codexCliPath,
      missionScriptPath,
      projectId: 'project.rh',
      missionId: 'mission.rh',
      pollIntervalMs: 2000,
      permissionProfileId: 'rh-host-boundary.1',
      trustedMcpServerIds: ['mcp.readonly'],
      trustedAppIds: ['app.readonly'],
    },
    runner,
  )
  const request = {
    schema_version: 'mathematical_research.mission_semantic_request.v1',
    operation: 'orient',
    input: {},
  }
  const result = await bridge.executeSemanticOperation(request, {
    rootThreadId: 'thread.root',
    executiveEpochId: 'epoch.root',
  })

  assert.deepEqual(result, { accepted: true })
  assert.deepEqual(capturedRequest, {
    schema_version: 'mathematical_research.mission_host_bridge_request.v1',
    action: 'execute_semantic_operation',
    binding: {
      project_id: 'project.rh',
      mission_id: 'mission.rh',
    },
    payload: {
      request,
      binding: {
        rootThreadId: 'thread.root',
        executiveEpochId: 'epoch.root',
      },
    },
  })

  const cursorKey = 'c'.repeat(64)
  await bridge.executeSemanticOperation(request, { rootThreadId: 'thread.root', executiveEpochId: 'epoch.root' },
    undefined, { cursor_mac_key: cursorKey })
  assert.equal(((capturedRequest as unknown as { payload: { root_query_context: { cursor_mac_key: string } } }).payload.root_query_context).cursor_mac_key, cursorKey)
  assert.equal('root_query_context' in request, false)
  assert.throws(() => bridge.executeSemanticOperation(request, { rootThreadId: 'thread.root', executiveEpochId: 'epoch.root' },
    undefined, { cursor_mac_key: 'SECRET_INVALID_KEY' }), /^Error: Private root query signing context is invalid$/)

  const candidateA1GrantRequest = {
    child_thread_id: 'thread.a1-review',
    assignment: 'Independently reconstruct the exact frozen complete-target claim.',
    context: { id: 'context:a1-review', revision: 1 },
    candidate_ref: {
      id: 'candidate:complete-rh',
      revision: 2,
      payload_sha256: 'a'.repeat(64),
    },
  }
  capturedRequest = undefined
  await bridge.issueCandidateA1ReviewGrant(candidateA1GrantRequest, {
    rootThreadId: 'thread.root',
    executiveEpochId: 'epoch.root',
    childThreadId: 'thread.a1-review',
    parentThreadId: 'thread.root',
    depth: 1,
  })
  assert.deepEqual(capturedRequest, {
    schema_version: 'mathematical_research.mission_host_bridge_request.v1',
    action: 'issue_candidate_a1_review_grant',
    binding: {
      project_id: 'project.rh',
      mission_id: 'mission.rh',
    },
    payload: {
      request: candidateA1GrantRequest,
      binding: {
        rootThreadId: 'thread.root',
        executiveEpochId: 'epoch.root',
        childThreadId: 'thread.a1-review',
        parentThreadId: 'thread.root',
        depth: 1,
      },
    },
  })

  const candidateA1Grant = {
    grant_id: 'grant.a1-review.1',
    assignment_id: 'assignment.a1-review.1',
  }
  const candidateA1ReviewRequest = { mode: 'retrieve' }
  capturedRequest = undefined
  await bridge.executeCandidateA1Review(candidateA1ReviewRequest, candidateA1Grant, {
    rootThreadId: 'thread.root',
    executiveEpochId: 'epoch.root',
    callerThreadId: 'thread.a1-review',
    parentThreadId: 'thread.root',
    depth: 1,
    turnId: 'turn.a1-review.1',
  })
  assert.deepEqual(capturedRequest, {
    schema_version: 'mathematical_research.mission_host_bridge_request.v1',
    action: 'execute_candidate_a1_review',
    binding: {
      project_id: 'project.rh',
      mission_id: 'mission.rh',
    },
    payload: {
      request: candidateA1ReviewRequest,
      grant: candidateA1Grant,
      binding: {
        rootThreadId: 'thread.root',
        executiveEpochId: 'epoch.root',
        callerThreadId: 'thread.a1-review',
        parentThreadId: 'thread.root',
        depth: 1,
        turnId: 'turn.a1-review.1',
      },
    },
  })

  const admissionCaseRequest = {
    candidate_ref: {
      id: 'candidate:complete-rh',
      revision: 2,
      payload_sha256: 'a'.repeat(64),
    },
  }
  capturedRequest = undefined
  await bridge.openCompleteClaimAdmissionCase(admissionCaseRequest, {
    rootThreadId: 'thread.root',
    executiveEpochId: 'epoch.root',
  })
  assert.deepEqual(capturedRequest, {
    schema_version: 'mathematical_research.mission_host_bridge_request.v1',
    action: 'open_complete_claim_admission_case',
    binding: {
      project_id: 'project.rh',
      mission_id: 'mission.rh',
    },
    payload: {
      request: admissionCaseRequest,
      binding: {
        rootThreadId: 'thread.root',
        executiveEpochId: 'epoch.root',
      },
    },
  })

  const admissionGrantRequest = {
    child_thread_id: 'thread.admission-reviewer',
    assignment: 'Independently reconstruct the exact frozen Admission Case.',
    context: { id: 'context:admission', revision: 1 },
    case_ref: {
      id: 'evidence:admission-case',
      revision: 1,
      payload_sha256: 'b'.repeat(64),
    },
  }
  capturedRequest = undefined
  await bridge.issueAdmissionReviewGrant(admissionGrantRequest, {
    rootThreadId: 'thread.root',
    executiveEpochId: 'epoch.root',
    childThreadId: 'thread.admission-reviewer',
    parentThreadId: 'thread.root',
    depth: 1,
  })
  assert.deepEqual(capturedRequest, {
    schema_version: 'mathematical_research.mission_host_bridge_request.v1',
    action: 'issue_admission_review_grant',
    binding: {
      project_id: 'project.rh',
      mission_id: 'mission.rh',
    },
    payload: {
      request: admissionGrantRequest,
      binding: {
        rootThreadId: 'thread.root',
        executiveEpochId: 'epoch.root',
        childThreadId: 'thread.admission-reviewer',
        parentThreadId: 'thread.root',
        depth: 1,
      },
    },
  })

  const admissionDecisionGrantRequest = {
    ...admissionGrantRequest,
    child_thread_id: 'thread.admission-admitter',
    assignment: 'Make the role-disjoint exact Admission decision.',
  }
  capturedRequest = undefined
  await bridge.issueAdmissionDecisionGrant(admissionDecisionGrantRequest, {
    rootThreadId: 'thread.root',
    executiveEpochId: 'epoch.root',
    childThreadId: 'thread.admission-admitter',
    parentThreadId: 'thread.root',
    depth: 1,
  })
  assert.deepEqual(capturedRequest, {
    schema_version: 'mathematical_research.mission_host_bridge_request.v1',
    action: 'issue_admission_decision_grant',
    binding: {
      project_id: 'project.rh',
      mission_id: 'mission.rh',
    },
    payload: {
      request: admissionDecisionGrantRequest,
      binding: {
        rootThreadId: 'thread.root',
        executiveEpochId: 'epoch.root',
        childThreadId: 'thread.admission-admitter',
        parentThreadId: 'thread.root',
        depth: 1,
      },
    },
  })

  const admissionGrant = {
    grant_id: 'grant.admission.1',
    assignment_id: 'assignment.admission.1',
  }
  const admissionReviewRequest = { mode: 'retrieve' }
  capturedRequest = undefined
  await bridge.executeAdmissionReview(admissionReviewRequest, admissionGrant, {
    rootThreadId: 'thread.root',
    executiveEpochId: 'epoch.root',
    callerThreadId: 'thread.admission-reviewer',
    parentThreadId: 'thread.root',
    depth: 1,
    turnId: 'turn.admission-reviewer.1',
  })
  assert.deepEqual(capturedRequest, {
    schema_version: 'mathematical_research.mission_host_bridge_request.v1',
    action: 'execute_admission_review',
    binding: {
      project_id: 'project.rh',
      mission_id: 'mission.rh',
    },
    payload: {
      request: admissionReviewRequest,
      grant: admissionGrant,
      binding: {
        rootThreadId: 'thread.root',
        executiveEpochId: 'epoch.root',
        callerThreadId: 'thread.admission-reviewer',
        parentThreadId: 'thread.root',
        depth: 1,
        turnId: 'turn.admission-reviewer.1',
      },
    },
  })

  const admissionDecisionRequest = {
    mode: 'submit',
    disposition: 'authorize_exact_delta',
    decision_basis: 'The exact frozen claim and review qualify.',
  }
  capturedRequest = undefined
  await bridge.executeAdmissionDecision(admissionDecisionRequest, admissionGrant, {
    rootThreadId: 'thread.root',
    executiveEpochId: 'epoch.root',
    callerThreadId: 'thread.admission-admitter',
    parentThreadId: 'thread.root',
    depth: 1,
    turnId: 'turn.admission-admitter.1',
  })
  assert.deepEqual(capturedRequest, {
    schema_version: 'mathematical_research.mission_host_bridge_request.v1',
    action: 'execute_admission_decision',
    binding: {
      project_id: 'project.rh',
      mission_id: 'mission.rh',
    },
    payload: {
      request: admissionDecisionRequest,
      grant: admissionGrant,
      binding: {
        rootThreadId: 'thread.root',
        executiveEpochId: 'epoch.root',
        callerThreadId: 'thread.admission-admitter',
        parentThreadId: 'thread.root',
        depth: 1,
        turnId: 'turn.admission-admitter.1',
      },
    },
  })

  capturedRequest = undefined
  await bridge.executeFormalAttempt(
    {
      selected_bet_sha256: 'b'.repeat(64),
      correction_basis: null,
    },
    {
      rootThreadId: 'thread.root',
      executiveEpochId: 'epoch.root',
    },
  )
  assert.deepEqual(capturedRequest, {
    schema_version: 'mathematical_research.mission_host_bridge_request.v1',
    action: 'execute_formal_attempt',
    binding: {
      project_id: 'project.rh',
      mission_id: 'mission.rh',
    },
    payload: {
      request: {
        selected_bet_sha256: 'b'.repeat(64),
        correction_basis: null,
      },
      binding: {
        rootThreadId: 'thread.root',
        executiveEpochId: 'epoch.root',
      },
      runtime: {
        release_root: repoRoot,
        release_commit: 'a'.repeat(40),
        state_root: path.join(runtimeDir, 'formal-attempt'),
        codex_executable: codexCliPath,
        codex_home: codexHome,
        outer_containment_id: 'rh-host-boundary.1',
        trusted_mcp_server_ids: ['mcp.readonly'],
        trusted_app_ids: ['app.readonly'],
        polling_cadence_seconds: 2,
      },
    },
  })

  capturedRequest = undefined
  await bridge.reconstruct()
  assert.deepEqual(capturedRequest, {
    schema_version: 'mathematical_research.mission_host_bridge_request.v1',
    action: 'reconstruct',
    include_owner_failure_diagnostic: true,
    binding: {
      project_id: 'project.rh',
      mission_id: 'mission.rh',
    },
    payload: {},
  })

  capturedRequest = undefined
  await bridge.hostSnapshot()
  assert.deepEqual(capturedRequest, {
    schema_version: 'mathematical_research.mission_host_bridge_request.v1',
    action: 'host_snapshot',
    include_owner_failure_diagnostic: true,
    binding: { project_id: 'project.rh', mission_id: 'mission.rh' },
    payload: {},
  })

  capturedRequest = undefined
  await bridge.authorizeExecutiveEpoch(TEST_AUTHORIZATION_CUT)
  assert.deepEqual(capturedRequest, {
    schema_version: 'mathematical_research.mission_host_bridge_request.v1',
    action: 'authorize_executive_epoch',
    binding: {
      project_id: 'project.rh',
      mission_id: 'mission.rh',
    },
    payload: { expected_cut: TEST_AUTHORIZATION_CUT },
  })

  capturedRequest = undefined
  await bridge.bindExecutiveEpoch({
    executiveEpochId: 'epoch.successor',
    rootThreadId: 'thread.successor',
    workspaceRoot,
  })
  assert.deepEqual(capturedRequest, {
    schema_version: 'mathematical_research.mission_host_bridge_request.v1',
    action: 'bind_executive_epoch',
    binding: {
      project_id: 'project.rh',
      mission_id: 'mission.rh',
    },
    payload: {
      executiveEpochId: 'epoch.successor',
      rootThreadId: 'thread.successor',
      workspaceRoot,
    },
  })

  capturedRequest = undefined
  await bridge.recordDirectFailedExecutiveEpoch({
    executiveEpochId: 'epoch.successor',
    reconciliation: {
      stage: 'goal_runtime',
      failure_reason: 'operator_stop',
    },
  })
  assert.deepEqual(capturedRequest, {
    schema_version: 'mathematical_research.mission_host_bridge_request.v1',
    action: 'record_direct_failed_executive_epoch',
    binding: {
      project_id: 'project.rh',
      mission_id: 'mission.rh',
    },
    payload: {
      executiveEpochId: 'epoch.successor',
      reconciliation: {
        stage: 'goal_runtime',
        failure_reason: 'operator_stop',
      },
    },
  })
  assert.deepEqual(fs.readdirSync(runtimeDir), [])
})

test('Python bridge carries shared research reads without grants and keeps query custody private', async () => {
  const fixture = bridgeFixture('rh-mission-bridge-research-read-')
  const request = {
    mode: 'retrieve',
    selection: {
      mode: 'search',
      purpose: 'Resolve the current branch obstruction.',
      query: 'saddle normalization',
      kinds: ['evidence'],
      page_size: 2,
      cursor: 'opaque.research.cursor',
    },
  }
  const binding = {
    rootThreadId: 'thread.root',
    executiveEpochId: 'epoch.root',
    callerThreadId: 'thread.helper',
    parentThreadId: 'thread.research',
    depth: 2,
  }
  const context = { cursor_mac_key: 'c'.repeat(64) }
  const result = {
    schema_version: 'mathematical_research.research_read_result.v2',
    project_id: fixture.config.projectId,
    mission_id: fixture.config.missionId,
    executive_epoch_id: binding.executiveEpochId,
    child_thread_id: binding.callerThreadId,
    mode: request.mode,
    project_commit_cut: 7,
    result: { items: [], next_cursor: null },
  }
  const originalRequest = structuredClone(request)
  let capturedRequest: unknown
  const bridge = new PythonMissionBridge(fixture.config, async (_executable, args) => {
    capturedRequest = JSON.parse(fs.readFileSync(args[args.indexOf('--request') + 1], 'utf8'))
    writeResponse(args, ownerEnvelope(result))
    return { exitCode: 0, terminationSignal: null, stdout: '', stderr: '', stderrTruncated: false }
  })

  assert.deepEqual(await bridge.executeResearchRead(request, binding, undefined, context), result)
  assert.deepEqual(capturedRequest, {
    schema_version: 'mathematical_research.mission_host_bridge_request.v1',
    action: 'execute_research_read',
    binding: { project_id: fixture.config.projectId, mission_id: fixture.config.missionId },
    payload: { request, binding, research_query_context: context },
  })
  assert.deepEqual(request, originalRequest)
  assert.equal(JSON.stringify(request).includes(context.cursor_mac_key), false)
  assert.equal(JSON.stringify(result).includes(context.cursor_mac_key), false)
  assert.deepEqual(fs.readdirSync(fixture.config.runtimeDir), [])
})

test('Python bridge preserves an owner rejection of a stale shared-research epoch binding', async () => {
  const fixture = bridgeFixture('rh-mission-bridge-research-epoch-')
  const ownerError = {
    code: 'research_read_binding_invalid',
    message: 'Shared research read does not name the live Mission epoch.',
  }
  let capturedBinding: unknown
  const bridge = new PythonMissionBridge(fixture.config, async (_executable, args) => {
    const input = JSON.parse(fs.readFileSync(args[args.indexOf('--request') + 1], 'utf8'))
    capturedBinding = input.payload.binding
    writeResponse(args, {
      ...ownerEnvelope({}),
      status: 'error',
      errors: [ownerError],
    })
    return { exitCode: 2, terminationSignal: null, stdout: '', stderr: '', stderrTruncated: false }
  })
  const binding = {
    rootThreadId: 'thread.root',
    executiveEpochId: 'epoch.previous',
    callerThreadId: 'thread.research',
    parentThreadId: 'thread.root',
    depth: 1,
  }

  await assert.rejects(
    () => bridge.executeResearchRead(
      { mode: 'usage' },
      binding,
      undefined,
      { cursor_mac_key: 'c'.repeat(64) },
    ),
    (error: unknown) => {
      assert.ok(error instanceof MissionBridgeError)
      assert.equal(error.exitCode, 2)
      assert.deepEqual(error.ownerErrors, [ownerError])
      return true
    },
  )
  assert.deepEqual(capturedBinding, binding)
  assert.deepEqual(fs.readdirSync(fixture.config.runtimeDir), [])
})

test('Python bridge rejects a successful process with a non-owner result envelope', async () => {
  const root = fs.mkdtempSync(path.join(os.tmpdir(), 'rh-mission-bridge-invalid-'))
  fs.mkdirSync(path.join(root, 'runtime'))
  const bridge = new PythonMissionBridge(
    {
      repoRoot: root,
      releaseSha: 'a'.repeat(40),
      missionWorkspaceRoot: root,
      runtimeDir: path.join(root, 'runtime'),
      codexHome: path.join(root, 'codex-home'),
      pythonPath: path.join(root, 'python'),
      codexCliPath: path.join(root, 'codex'),
      missionScriptPath: path.join(root, 'rh_mission.py'),
      projectId: 'project.rh',
      missionId: 'mission.rh',
      pollIntervalMs: 2000,
      permissionProfileId: 'rh-host-boundary.1',
      trustedMcpServerIds: [],
      trustedAppIds: [],
    },
    async (_executable, args) => {
      writeResponse(args, { status: 'ok' })
      return { exitCode: 0, terminationSignal: null, stdout: '', stderr: '', stderrTruncated: false }
    },
  )

  await assert.rejects(
    () => bridge.reconstruct(),
    (error: unknown) => {
      assert.ok(error instanceof MissionBridgeError)
      assert.match(error.message, /wrong closed result envelope/)
      assert.equal(error.exitCode, 0)
      assert.equal(error.terminationSignal, null)
      return true
    },
  )
})

test('Python bridge delivers the exact bounded checkpoint-source warning without changing semantic data', async () => {
  const fixture = bridgeFixture('rh-mission-bridge-checkpoint-source-warning-')
  const warning = {
    code: 'checkpoint_source_capture_failed_writer_reacquired',
    reason_code: 'checkpoint_source_capture_failed',
    database_bytes: 4096,
    handoff_elapsed_ms: 17,
  } as const
  const data = {
    schema_version: 'mathematical_research.mission_semantic_result.v1',
    operation: 'checkpoint',
    status: 'completed',
    result: {
      checkpoint_id: 'checkpoint.fixture',
      executive_epoch_id: 'epoch.root',
      state: 'checkpointed',
    },
    error: null,
  }
  let observed: unknown = null
  const bridge = new PythonMissionBridge(fixture.config, async (_executable, args) => {
    writeResponse(args, ownerEnvelope(data, [warning]))
    return { exitCode: 0, terminationSignal: null, stdout: '', stderr: '', stderrTruncated: false }
  })

  const result = await bridge.executeSemanticOperation(
    { schema_version: 'mathematical_research.mission_semantic_request.v1', operation: 'checkpoint', input: {} },
    { rootThreadId: 'thread.root', executiveEpochId: 'epoch.root' },
    undefined,
    undefined,
    (value) => {
      observed = structuredClone(value)
      return Promise.reject(new Error('injected non-authoritative observer failure'))
    },
  )

  assert.deepEqual(result, data)
  assert.deepEqual(observed, warning)
  assert.equal(Object.hasOwn(result, 'warnings'), false)
  assert.deepEqual(fs.readdirSync(fixture.config.runtimeDir), [])
})

test('Python bridge delivers a writer-preserved skipped-snapshot checkpoint warning', async () => {
  const fixture = bridgeFixture('rh-mission-bridge-checkpoint-source-skipped-')
  const warning = {
    code: 'checkpoint_source_snapshot_skipped_writer_preserved',
    reason_code: 'checkpoint_source_busy',
    database_bytes: null,
    handoff_elapsed_ms: 3,
  } as const
  const data = {
    schema_version: 'mathematical_research.mission_semantic_result.v1',
    operation: 'checkpoint',
    status: 'completed',
    result: {
      checkpoint_id: 'checkpoint.fixture.busy',
      executive_epoch_id: 'epoch.root',
      state: 'checkpointed',
    },
    error: null,
  }
  let observed: unknown = null
  const bridge = new PythonMissionBridge(fixture.config, async (_executable, args) => {
    writeResponse(args, ownerEnvelope(data, [warning]))
    return { exitCode: 0, terminationSignal: null, stdout: '', stderr: '', stderrTruncated: false }
  })

  const result = await bridge.executeSemanticOperation(
    { schema_version: 'mathematical_research.mission_semantic_request.v1', operation: 'checkpoint', input: {} },
    { rootThreadId: 'thread.root', executiveEpochId: 'epoch.root' },
    undefined,
    undefined,
    (value) => { observed = structuredClone(value) },
  )

  assert.deepEqual(result, data)
  assert.deepEqual(observed, warning)
  assert.deepEqual(fs.readdirSync(fixture.config.runtimeDir), [])
})

test('Python bridge preserves capacity-skip diagnostics and rejects malformed capacity warnings', async () => {
  const fixture = bridgeFixture('rh-mission-bridge-checkpoint-capacity-')
  const reserve = 2 * 1024 ** 3
  const warning = {
    code: 'checkpoint_source_snapshot_skipped_writer_preserved',
    reason_code: 'checkpoint_source_insufficient_capacity',
    database_bytes: 4096,
    handoff_elapsed_ms: 3,
    capacity_required_bytes: reserve + 4096,
    capacity_available_bytes: reserve + 4095,
    capacity_reserve_bytes: reserve,
  }
  const data = {
    schema_version: 'mathematical_research.mission_semantic_result.v1',
    operation: 'checkpoint', status: 'completed', error: null,
    result: { checkpoint_id: 'checkpoint.fixture.capacity', executive_epoch_id: 'epoch.root', state: 'checkpointed' },
  }
  const { capacity_available_bytes: _available, ...missingCapacity } = warning
  const invalid = [
    missingCapacity,
    { ...warning, capacity_available_bytes: reserve + 4096 },
    { ...warning, capacity_reserve_bytes: reserve - 1 },
    { ...warning, capacity_required_bytes: reserve + 4097 },
    { ...warning, capacity_available_bytes: 0.5 },
    { ...warning, reason_code: 'checkpoint_source_busy' },
  ]
  const responses = [ownerEnvelope(data, [warning]), ...invalid.map(value => ownerEnvelope(data, [value]))]
  const bridge = new PythonMissionBridge(fixture.config, async (_executable, args) => {
    const response = responses.shift()
    assert.ok(response)
    writeResponse(args, response)
    return { exitCode: 0, terminationSignal: null, stdout: '', stderr: '', stderrTruncated: false }
  })
  const request = { schema_version: 'mathematical_research.mission_semantic_request.v1', operation: 'checkpoint', input: {} }
  const binding = { rootThreadId: 'thread.root', executiveEpochId: 'epoch.root' }
  let observed: unknown = null
  const result = await bridge.executeSemanticOperation(request, binding, undefined, undefined,
    value => { observed = structuredClone(value) })
  assert.deepEqual(result, data)
  assert.deepEqual(observed, warning)
  for (const _invalid of invalid) {
    await assert.rejects(() => bridge.executeSemanticOperation(request, binding),
      (error: unknown) => {
        assert.ok(error instanceof CheckpointDispositionUnverifiedBridgeError)
        assert.equal(error.processDiagnostic.responseError, 'invalid_owner_envelope')
        return true
      })
  }
  assert.equal(responses.length, 0)
  assert.deepEqual(fs.readdirSync(fixture.config.runtimeDir), [])
})

test('Python bridge delivers a source-operation teardown warning after writer revalidation', async () => {
  const fixture = bridgeFixture('rh-mission-bridge-checkpoint-source-teardown-')
  const warning = {
    code: 'checkpoint_source_operation_teardown_failed_writer_revalidated',
    reason_code: 'checkpoint_source_published',
    database_bytes: 4096,
    handoff_elapsed_ms: 9,
  } as const
  const data = {
    schema_version: 'mathematical_research.mission_semantic_result.v1',
    operation: 'checkpoint',
    status: 'completed',
    result: {
      checkpoint_id: 'checkpoint.fixture.teardown',
      executive_epoch_id: 'epoch.root',
      state: 'checkpointed',
    },
    error: null,
  }
  let observed: unknown = null
  const bridge = new PythonMissionBridge(fixture.config, async (_executable, args) => {
    writeResponse(args, ownerEnvelope(data, [warning]))
    return { exitCode: 0, terminationSignal: null, stdout: '', stderr: '', stderrTruncated: false }
  })

  const result = await bridge.executeSemanticOperation(
    { schema_version: 'mathematical_research.mission_semantic_request.v1', operation: 'checkpoint', input: {} },
    { rootThreadId: 'thread.root', executiveEpochId: 'epoch.root' },
    undefined,
    undefined,
    (value) => { observed = structuredClone(value) },
  )

  assert.deepEqual(result, data)
  assert.deepEqual(observed, warning)
  assert.deepEqual(fs.readdirSync(fixture.config.runtimeDir), [])
})

test('Python bridge preserves a committed checkpoint while surfacing unsafe source handoff', async () => {
  const fixture = bridgeFixture('rh-mission-bridge-checkpoint-source-unsafe-')
  const checkpoint = {
    checkpoint_id: 'checkpoint.fixture.unsafe',
    executive_epoch_id: 'epoch.root',
    state: 'checkpointed',
  }
  const ownerError = {
    code: 'checkpoint_committed_source_handoff_failed',
    reason_code: 'checkpoint_source_reacquisition_failed',
    message: 'research checkpoint committed, but its operational source handoff failed',
    checkpoint_completed: true,
    checkpoint_id: checkpoint.checkpoint_id,
    executive_epoch_id: checkpoint.executive_epoch_id,
    checkpoint_state: checkpoint.state,
    source_publication_state: 'published',
    continuation_safety: 'unsafe',
  }
  const bridge = new PythonMissionBridge(fixture.config, async (_executable, args) => {
    writeResponse(args, {
      schema_version: 'tool_result.v1',
      tool_id: 'tool.mathematical_research.rh_mission',
      status: 'error',
      verb: 'host-bridge',
      summary: 'Research checkpoint committed, but its operational source handoff failed.',
      data: {
        canonical_effect: 'none',
        mathematical_effect: 'none',
        checkpoint_completed: true,
        checkpoint,
        source_publication_state: 'published',
        source_handoff_failure_code: 'checkpoint_source_reacquisition_failed',
        continuation_safety: 'unsafe',
      },
      warnings: [],
      errors: [ownerError],
    })
    return { exitCode: 1, terminationSignal: null, stdout: '', stderr: '', stderrTruncated: false }
  })

  await assert.rejects(
    () => bridge.executeSemanticOperation(
      { schema_version: 'mathematical_research.mission_semantic_request.v1', operation: 'checkpoint', input: {} },
      { rootThreadId: 'thread.root', executiveEpochId: 'epoch.root' },
    ),
    (error: unknown) => {
      assert.ok(error instanceof CheckpointCommittedSourceHandoffBridgeError)
      assert.deepEqual(error.checkpoint, checkpoint)
      assert.equal(error.continuationSafety, 'unsafe')
      assert.equal(error.sourcePublicationState, 'published')
      assert.equal(
        error.sourceHandoffFailureCode,
        'checkpoint_source_reacquisition_failed',
      )
      assert.deepEqual(error.ownerErrors, [ownerError])
      assert.match(error.message, /checkpoint committed/i)
      assert.match(error.message, /do not replay/i)
      return true
    },
  )
  assert.deepEqual(fs.readdirSync(fixture.config.runtimeDir), [])
})

test('Python bridge preserves a committed checkpoint while surfacing unverified writer state', async () => {
  const fixture = bridgeFixture('rh-mission-bridge-checkpoint-source-unverified-')
  const checkpoint = {
    checkpoint_id: 'checkpoint.fixture.unverified',
    executive_epoch_id: 'epoch.root',
    state: 'checkpointed',
  }
  const ownerError = {
    code: 'checkpoint_committed_source_handoff_failed',
    reason_code: 'checkpoint_source_writer_state_unverified',
    message: 'research checkpoint committed, but writer state is unverified',
    checkpoint_completed: true,
    checkpoint_id: checkpoint.checkpoint_id,
    executive_epoch_id: checkpoint.executive_epoch_id,
    checkpoint_state: checkpoint.state,
    source_publication_state: 'unknown',
    continuation_safety: 'unverified',
  }
  const bridge = new PythonMissionBridge(fixture.config, async (_executable, args) => {
    writeResponse(args, {
      schema_version: 'tool_result.v1',
      tool_id: 'tool.mathematical_research.rh_mission',
      status: 'error',
      verb: 'host-bridge',
      summary: 'Research checkpoint committed, but its operational source handoff failed.',
      data: {
        canonical_effect: 'none',
        mathematical_effect: 'none',
        checkpoint_completed: true,
        checkpoint,
        source_publication_state: 'unknown',
        source_handoff_failure_code: 'checkpoint_source_writer_state_unverified',
        continuation_safety: 'unverified',
      },
      warnings: [],
      errors: [ownerError],
    })
    return { exitCode: 1, terminationSignal: null, stdout: '', stderr: '', stderrTruncated: false }
  })

  await assert.rejects(
    () => bridge.executeSemanticOperation(
      { schema_version: 'mathematical_research.mission_semantic_request.v1', operation: 'checkpoint', input: {} },
      { rootThreadId: 'thread.root', executiveEpochId: 'epoch.root' },
    ),
    (error: unknown) => {
      assert.ok(error instanceof CheckpointCommittedSourceHandoffBridgeError)
      assert.deepEqual(error.checkpoint, checkpoint)
      assert.equal(error.continuationSafety, 'unverified')
      assert.equal(error.sourcePublicationState, 'unknown')
      assert.equal(
        error.sourceHandoffFailureCode,
        'checkpoint_source_writer_state_unverified',
      )
      return true
    },
  )
  assert.deepEqual(fs.readdirSync(fixture.config.runtimeDir), [])
})

test('Python bridge preserves a committed checkpoint with safe writer and source integrity failure', async () => {
  const fixture = bridgeFixture('rh-mission-bridge-checkpoint-source-safe-')
  const checkpoint = {
    checkpoint_id: 'checkpoint.fixture.safe',
    executive_epoch_id: 'epoch.root',
    state: 'checkpointed',
  }
  const ownerError = {
    code: 'checkpoint_committed_source_handoff_failed',
    reason_code: 'checkpoint_source_path_unsafe',
    message: 'research checkpoint committed, but its source path is unsafe',
    checkpoint_completed: true,
    checkpoint_id: checkpoint.checkpoint_id,
    executive_epoch_id: checkpoint.executive_epoch_id,
    checkpoint_state: checkpoint.state,
    source_publication_state: 'published',
    continuation_safety: 'safe',
  }
  const bridge = new PythonMissionBridge(fixture.config, async (_executable, args) => {
    writeResponse(args, {
      schema_version: 'tool_result.v1',
      tool_id: 'tool.mathematical_research.rh_mission',
      status: 'error',
      verb: 'host-bridge',
      summary: 'Research checkpoint committed, but its operational source handoff failed.',
      data: {
        canonical_effect: 'none',
        mathematical_effect: 'none',
        checkpoint_completed: true,
        checkpoint,
        source_publication_state: 'published',
        source_handoff_failure_code: 'checkpoint_source_path_unsafe',
        continuation_safety: 'safe',
      },
      warnings: [],
      errors: [ownerError],
    })
    return { exitCode: 1, terminationSignal: null, stdout: '', stderr: '', stderrTruncated: false }
  })

  await assert.rejects(
    () => bridge.executeSemanticOperation(
      { schema_version: 'mathematical_research.mission_semantic_request.v1', operation: 'checkpoint', input: {} },
      { rootThreadId: 'thread.root', executiveEpochId: 'epoch.root' },
    ),
    (error: unknown) => {
      assert.ok(error instanceof CheckpointCommittedSourceHandoffBridgeError)
      assert.deepEqual(error.checkpoint, checkpoint)
      assert.equal(error.continuationSafety, 'safe')
      assert.equal(error.sourcePublicationState, 'published')
      assert.equal(error.sourceHandoffFailureCode, 'checkpoint_source_path_unsafe')
      return true
    },
  )
  assert.deepEqual(fs.readdirSync(fixture.config.runtimeDir), [])
})

test('Python bridge lets an exact checkpoint finish across ordinary cancellation', async () => {
  const fixture = bridgeFixture('rh-mission-bridge-checkpoint-cancel-')
  const controller = new AbortController()
  let started!: () => void
  const didStart = new Promise<void>((resolve) => { started = resolve })
  let finish!: () => void
  const mayFinish = new Promise<void>((resolve) => { finish = resolve })
  const data = {
    schema_version: 'mathematical_research.mission_semantic_result.v1',
    operation: 'checkpoint',
    status: 'completed',
    result: {
      checkpoint_id: 'checkpoint.fixture.cancel',
      executive_epoch_id: 'epoch.root',
      state: 'checkpointed',
    },
    error: null,
  }
  let commandSignalAborted = false
  const bridge = new PythonMissionBridge(fixture.config, async (_executable, args, options) => {
    options.signal.addEventListener('abort', () => { commandSignalAborted = true }, { once: true })
    started()
    await mayFinish
    writeResponse(args, ownerEnvelope(data))
    return { exitCode: 0, terminationSignal: null, stdout: '', stderr: '', stderrTruncated: false }
  })

  const pending = bridge.executeSemanticOperation(
    { schema_version: 'mathematical_research.mission_semantic_request.v1', operation: 'checkpoint', input: {} },
    { rootThreadId: 'thread.root', executiveEpochId: 'epoch.root' },
    controller.signal,
  )
  await didStart
  controller.abort('operator_stop')
  assert.equal(commandSignalAborted, false)
  finish()

  assert.deepEqual(await pending, data)
  assert.equal(commandSignalAborted, false)
  assert.deepEqual(fs.readdirSync(fixture.config.runtimeDir), [])
})

test('Python bridge marks a settled malformed checkpoint result as disposition-unverified', async () => {
  const fixture = bridgeFixture('rh-mission-bridge-checkpoint-unverified-output-')
  const controller = new AbortController()
  const bridge = new PythonMissionBridge(fixture.config, async (_executable, args) => {
    writeResponse(args, ownerEnvelope({
      operation: 'checkpoint',
      status: 'completed',
      result: {
        checkpoint_id: 'checkpoint.fixture.unverified-output',
        executive_epoch_id: 'epoch.root',
        state: 'checkpointed',
      },
    }))
    controller.abort('operator_stop')
    return { exitCode: 0, terminationSignal: null, stdout: '', stderr: '', stderrTruncated: false }
  })

  await assert.rejects(
    () => bridge.executeSemanticOperation(
      { schema_version: 'mathematical_research.mission_semantic_request.v1', operation: 'checkpoint', input: {} },
      { rootThreadId: 'thread.root', executiveEpochId: 'epoch.root' },
      controller.signal,
    ),
    (error: unknown) => {
      assert.ok(error instanceof CheckpointDispositionUnverifiedBridgeError)
      assert.equal(error.rootThreadId, 'thread.root')
      assert.equal(error.executiveEpochId, 'epoch.root')
      assert.equal(error.processDiagnostic.responseError, 'checkpoint_disposition_unverified')
      return true
    },
  )
  assert.deepEqual(fs.readdirSync(fixture.config.runtimeDir), [])
})

test('Python bridge distinguishes an exact precommit rejection from a racing ordinary cancellation', async () => {
  const fixture = bridgeFixture('rh-mission-bridge-checkpoint-precommit-')
  const controller = new AbortController()
  let invocation = 0
  const rejected = {
    schema_version: 'mathematical_research.mission_semantic_result.v1',
    operation: 'checkpoint',
    status: 'rejected',
    result: null,
    error: {
      code: 'mission_checkpoint_rejected',
      message: 'current work is not ready for a truthful checkpoint',
      property: 'checkpoint_domain_invariants',
      failure_scope: 'call',
      correction: 'continue_epoch_before_checkpoint',
    },
  }
  const bridge = new PythonMissionBridge(fixture.config, async (_executable, args) => {
    invocation += 1
    writeResponse(args, ownerEnvelope(rejected))
    if (invocation === 2) controller.abort('operator_stop')
    return { exitCode: 0, terminationSignal: null, stdout: '', stderr: '', stderrTruncated: false }
  })
  const request = {
    schema_version: 'mathematical_research.mission_semantic_request.v1',
    operation: 'checkpoint',
    input: {},
  }
  const binding = { rootThreadId: 'thread.root', executiveEpochId: 'epoch.root' }

  assert.deepEqual(await bridge.executeSemanticOperation(request, binding), rejected)
  await assert.rejects(
    () => bridge.executeSemanticOperation(request, binding, controller.signal),
    (error: unknown) => {
      assert.ok(error instanceof MissionBridgeCancelledError)
      assert.equal(error.reason, 'operator_stop')
      return true
    },
  )
  assert.deepEqual(fs.readdirSync(fixture.config.runtimeDir), [])
})

test('Python bridge reconciles inconsistent or absent exact checkpoint process results', async () => {
  const fixture = bridgeFixture('rh-mission-bridge-checkpoint-process-disposition-')
  let invocation = 0
  const bridge = new PythonMissionBridge(fixture.config, async (_executable, args) => {
    invocation += 1
    if (invocation === 1) {
      writeResponse(args, ownerEnvelope({
        schema_version: 'mathematical_research.mission_semantic_result.v1',
        operation: 'checkpoint',
        status: 'completed',
        result: {
          checkpoint_id: 'checkpoint.fixture.inconsistent-process',
          executive_epoch_id: 'epoch.root',
          state: 'checkpointed',
        },
        error: null,
      }))
      return { exitCode: 1, terminationSignal: null, stdout: '', stderr: '', stderrTruncated: false }
    }
    throw new Error('simulated runner disposition loss')
  })
  const invoke = () => bridge.executeSemanticOperation(
    { schema_version: 'mathematical_research.mission_semantic_request.v1', operation: 'checkpoint', input: {} },
    { rootThreadId: 'thread.root', executiveEpochId: 'epoch.root' },
  )

  for (const responseError of ['checkpoint_disposition_unverified', 'Error']) {
    await assert.rejects(invoke, (error: unknown) => {
      assert.ok(error instanceof CheckpointDispositionUnverifiedBridgeError)
      assert.equal(error.rootThreadId, 'thread.root')
      assert.equal(error.executiveEpochId, 'epoch.root')
      assert.equal(error.processDiagnostic.responseError, responseError)
      return true
    })
  }
  assert.deepEqual(fs.readdirSync(fixture.config.runtimeDir), [])
})

test('Python bridge keeps explicit force connected after an exact checkpoint starts', async () => {
  const fixture = bridgeFixture('rh-mission-bridge-checkpoint-force-')
  let started!: () => void
  const didStart = new Promise<void>((resolve) => { started = resolve })
  let ordinarySignalAborted = false
  const bridge = new PythonMissionBridge(fixture.config, async (_executable, _args, options) => {
    options.signal.addEventListener('abort', () => { ordinarySignalAborted = true }, { once: true })
    started()
    await new Promise<void>((resolve) => {
      options.forceSignal.addEventListener('abort', () => resolve(), { once: true })
    })
    return { exitCode: null, terminationSignal: 'SIGUSR2', stdout: '', stderr: '', stderrTruncated: false }
  })
  const pending = bridge.executeSemanticOperation(
    { schema_version: 'mathematical_research.mission_semantic_request.v1', operation: 'checkpoint', input: {} },
    { rootThreadId: 'thread.root', executiveEpochId: 'epoch.root' },
  )

  await didStart
  const forcing = bridge.cancelOutstanding('explicit_force_stop')
  await assert.rejects(pending, (error: unknown) => {
    assert.ok(error instanceof MissionBridgeCancelledError)
    assert.equal(error.reason, 'explicit_force_stop')
    return true
  })
  await forcing
  assert.equal(ordinarySignalAborted, false)
  assert.deepEqual(fs.readdirSync(fixture.config.runtimeDir), [])
})

test('Python bridge rejects warning drift and warnings outside a successful checkpoint', async () => {
  const fixture = bridgeFixture('rh-mission-bridge-invalid-checkpoint-source-warning-')
  const valid = {
    code: 'checkpoint_source_capture_failed_writer_reacquired',
    reason_code: 'checkpoint_source_capture_failed',
    database_bytes: 4096,
    handoff_elapsed_ms: 17,
  }
  const validPreserved = {
    code: 'checkpoint_source_snapshot_skipped_writer_preserved',
    reason_code: 'checkpoint_source_busy',
    database_bytes: null,
    handoff_elapsed_ms: 3,
  }
  const checkpointData = {
    schema_version: 'mathematical_research.mission_semantic_result.v1',
    operation: 'checkpoint',
    status: 'completed',
    result: {
      checkpoint_id: 'checkpoint.fixture',
      executive_epoch_id: 'epoch.root',
      state: 'checkpointed',
    },
    error: null,
  }
  const responses = [
    ownerEnvelope({ reconstructed: true }, [valid]),
    ownerEnvelope(checkpointData, [{ ...valid, extra: true }]),
    ownerEnvelope(checkpointData, [{ ...valid, reason_code: 'not-bounded!' }]),
    ownerEnvelope(checkpointData, [{ ...valid, database_bytes: 0 }]),
    ownerEnvelope(checkpointData, [{ ...valid, database_bytes: 1.5 }]),
    ownerEnvelope(checkpointData, [{ ...valid, handoff_elapsed_ms: -1 }]),
    ownerEnvelope(checkpointData, [{ ...valid, handoff_elapsed_ms: Number.MAX_SAFE_INTEGER + 1 }]),
    ownerEnvelope(checkpointData, [valid, valid]),
    ownerEnvelope(checkpointData, [{ ...valid, database_bytes: null }]),
    ownerEnvelope(checkpointData, [{ ...validPreserved, reason_code: 'checkpoint_source_copy_failed' }]),
    ownerEnvelope({ operation: 'orient', status: 'completed', result: {} }, [valid]),
  ]
  const bridge = new PythonMissionBridge(fixture.config, async (_executable, args) => {
    const response = responses.shift()
    assert.ok(response)
    writeResponse(args, response)
    return { exitCode: 0, terminationSignal: null, stdout: '', stderr: '', stderrTruncated: false }
  })
  const binding = { rootThreadId: 'thread.root', executiveEpochId: 'epoch.root' }
  await assert.rejects(() => bridge.reconstruct(), /wrong closed result envelope/)
  for (let index = 0; index < 9; index += 1) {
    await assert.rejects(
      () => bridge.executeSemanticOperation(
        { schema_version: 'mathematical_research.mission_semantic_request.v1', operation: 'checkpoint', input: {} },
        binding,
      ),
      (error: unknown) => {
        assert.ok(error instanceof CheckpointDispositionUnverifiedBridgeError)
        assert.equal(error.processDiagnostic.responseError, 'invalid_owner_envelope')
        return true
      },
    )
  }
  await assert.rejects(
    () => bridge.executeSemanticOperation(
      { schema_version: 'mathematical_research.mission_semantic_request.v1', operation: 'orient', input: {} },
      binding,
    ),
    /wrong closed result envelope/,
  )
  assert.equal(responses.length, 0)
  assert.deepEqual(fs.readdirSync(fixture.config.runtimeDir), [])
})

async function exerciseRole1FormalBridge(installedRoot?: string): Promise<void> {
  const fixture = bridgeFixture('rh-mission-bridge-cross-language-')
  const installed = installedRoot === undefined ? null : readReleaseModelRuntimeProfile(installedRoot)
  const releaseSha = installed?.release_sha ?? 'a'.repeat(40)
  const releaseRoot = installed?.release_root ?? fixture.config.repoRoot
  const runtimeDir = path.join(fixture.root, 'real-runtime')
  const codexHome = path.join(fixture.root, 'real-codex-home')
  const missionWorkspaceRoot = path.join(fixture.root, 'real-workspace')
  // Keep the synthetic Mission isolated under its actual supported scientific target.
  const projectId = RH_PROJECT_ID
  const missionId = 'mission.rh.bridge'
  const python = resolvePythonExecutable(SOURCE_REPO_ROOT)
  fs.mkdirSync(runtimeDir, { mode: 0o700 })
  fs.mkdirSync(codexHome, { mode: 0o700 })
  initializeParticipantWorkspace(python, missionWorkspaceRoot, projectId, missionId, releaseSha,
    path.join(fixture.root, 'model-projection.json'), false, SOURCE_REPO_ROOT)
  const pythonPath = await fixtureBridgePython(fixture.root, installed?.release_root ?? SOURCE_REPO_ROOT, python)
  const config: MissionBridgeConfig = {
    ...fixture.config,
    repoRoot: releaseRoot,
    releaseSha,
    missionWorkspaceRoot,
    runtimeDir,
    codexHome,
    pythonPath,
    codexCliPath: installed?.native_runtime.cli_path ?? process.execPath,
    missionScriptPath: path.join(installed?.release_root ?? SOURCE_REPO_ROOT, 'scripts', 'tools', 'rh_mission.py'),
    projectId,
    missionId,
  }
  const bridge = new PythonMissionBridge(config)
  try {
    const admission = await bridge.admitParticipantRuntime()
    assert.equal(admission.status, 'admitted')
    assert.equal(admission.mission_id, missionId)
    const initialSnapshot = await bridge.hostSnapshot()
    assert.equal(initialSnapshot.schema_version, 'mathematical_research.mission_host_snapshot.v4')
    const initialState = initialSnapshot.current_state as JsonObject
    const initialOrientation = initialSnapshot.executive_orientation as JsonObject
    assert.equal(initialState.schema_version, 'mathematical_research.mission_host_current_state.v2')
    assert.equal(initialOrientation.schema_version, 'mathematical_research.executive_orientation.v3')
    assert.equal(Object.hasOwn(initialOrientation, 'strategy_ground'), false)
    assert.equal(((initialState.mission as JsonObject).summary as JsonObject).scientific_context_id, null)
    assert.equal((initialOrientation.mission as JsonObject).scientific_context_id, null)
    assert.deepEqual(initialOrientation.scientific_context, {
      state: 'unbound', binding: null, root_reference: null, root_updated_at: null, purpose: null, question: null,
      known_omissions: [], restricted_uses: [], restrictions: [], independence_treatment: null,
      treatments: [], source_changes: [], activity_since_root: null, exposed_child_heads: [], unavailable: [],
    })
    // This current-release transport fixture establishes a continuing Role1
    // through the actual organization owner. The legacy whole-Store epoch-cut
    // launch cycle is not the authority used by the selected participant design.
    const participantId = 'participant.rh.bridge.role1'
    const launchId = 'launch.rh.bridge.role1'
    const dispatchId = 'dispatch.rh.bridge.role1'
    const binding = { participantId, executionId: 'execution.rh.bridge.role1', nativeThreadId: 'thread.rh.bridge.role1' }
    const established = await bridge.executeOrganizationOperation({
      operation_id: 'bridge-role1.bootstrap', operation: 'bootstrap', input: {
        participant_id: participantId, launch_id: launchId,
        mandate: 'Exercise the current Role1 formal bridge while retaining exact scientific and execution authority.',
        maintenance_scopes: [],
      },
    }, undefined, true)
    assert.equal(established.status, 'completed')
    assert.ok(Array.isArray(established.changes))
    const launch = (established.changes as JsonObject[]).find(item => item.record_kind === 'launch' && item.record_id === launchId)
    assert.ok(launch)
    const dispatch = { launch_id: launchId, expected_revision: launch.revision,
      expected_payload_digest: launch.payload_digest, dispatch_id: dispatchId }
    const admitted = await bridge.executeOrganizationOperation({
      operation_id: 'bridge-role1.dispatch', operation: 'authorize_dispatch', input: dispatch,
    }, undefined, true)
    assert.equal((admitted.result as JsonObject).disposition, 'dispatch')
    // A new decision using the stale launch revision must fail through the
    // real owner, without either reusing or inventing the original dispatch.
    await assert.rejects(() => bridge.executeOrganizationOperation({
      operation_id: 'bridge-role1.stale-dispatch', operation: 'authorize_dispatch',
      input: { ...dispatch, dispatch_id: 'dispatch.rh.bridge.stale' },
    }, undefined, true), (error: unknown) => {
      assert.ok(error instanceof MissionBridgeError)
      assert.deepEqual(error.ownerErrors.map(item => (item as JsonObject).code), ['invalid_invocation'],
        JSON.stringify({ ownerErrors: error.ownerErrors, processDiagnostic: error.processDiagnostic }))
      assert.match(String((error.ownerErrors[0] as JsonObject).message), /relevant organization revision changed/)
      return true
    })
    const materialized = await bridge.executeOrganizationOperation({
      operation_id: 'bridge-role1.materialization', operation: 'bind_materialization', input: {
        launch_id: launchId, dispatch_id: dispatchId, execution_id: binding.executionId, native_thread_id: binding.nativeThreadId,
      },
    }, undefined, true)
    assert.equal((materialized.result as JsonObject).disposition, 'continue')
    const orientation = await bridge.participantOrientation(binding)
    assert.equal(orientation.schema_version, 'mathematical_research.participant_orientation.v1')
    assert.equal(((orientation.participant as JsonObject).authorization as JsonObject).role, 'role1')
    assert.equal(orientation.historical_checkpoint_is_current_authority, false)
    assert.deepEqual((orientation.scientific_inheritance as JsonObject).scientific_context, initialOrientation.scientific_context)
    // Exercise the actual read snapshot through Python. The bridge must accept
    // every stage emitted together, while keeping them out of the returned data.
    const query = { cursor_mac_key: 'e'.repeat(64) }
    const valid = { mode: 'retrieve', selection: { mode: 'read', purpose: 'Read the current fixture Strategy.',
      ids: ['strategy:strategy.theta.1'] } }
    const observed: OwnerOperationStageTimings[] = []
    const result = await bridge.executeParticipantResearchRead(valid, binding, undefined, query, undefined,
      timings => { observed.push(timings) })
    assert.equal(result.participant_id, participantId)
    assert.equal((result.result as JsonObject).mode, 'read')
    assert.equal(Object.hasOwn(result, 'owner_stage_timings'), false)
    assert.equal(observed.length, 1, 'the complete Python timing snapshot must reach the read observer')
    for (const stage of ['bridge_dispatch', 'semantic_dispatch', 'research_snapshot', 'read_authority',
      'read_selection', 'read_records', 'read_navigation']) {
      const measured = observed[0]![stage]
      assert.ok(measured, stage)
      assert.ok(measured.calls > 0, stage)
      assert.equal(measured.failed_calls, 0, stage)
    }
    if (installed) {
      const projection = JSON.parse(fs.readFileSync(path.join(releaseRoot, '.vector-mosaic-rh-mission-model-projection.json'), 'utf8'))
      const schema = projection.research_read_tool.request_schema
      const invalid = { mode: 'retrieve', selection: { mode: 'discover', purpose: 'Find a fixture source.',
        query: 'fixture query', source_families: ['sensitive fixture value'] } }
      await assert.rejects(bridge.executeParticipantResearchRead(invalid, binding, undefined, query), error => {
        assert.ok(error instanceof MissionBridgeError)
        assert.deepEqual(error.ownerErrors.map(item => (item as JsonObject).location), ['$.selection.source_families'])
        const correction = participantResearchReadCorrection(error, invalid, schema)
        assert.ok(correction)
        assert.equal(correction.enclosing_location, '$.selection')
        assert.equal(correction.mode, 'discover')
        const fields = correction.allowed_fields as string[]
        assert.ok(fields.includes('corpora') && fields.includes('source_ids'))
        assert.doesNotMatch(JSON.stringify(correction), /source_families|sensitive fixture value|fixture query/)
        assert.deepEqual(correction.usage_call, { tool: 'rh_mission_research_read', arguments: { mode: 'usage' } })
        return true
      })
      const usage = { mode: 'usage' }
      const succeeded = await bridge.executeParticipantResearchRead(usage, binding, undefined, query)
      assert.deepEqual((succeeded.result as JsonObject).selection_schema,
        schema.oneOf.find((form: JsonObject) => (form.properties as JsonObject).selection).properties.selection)
      assert.equal(succeeded.project_commit_cut, result.project_commit_cut)
      await assert.rejects(bridge.executeParticipantResearchRead(valid, { ...binding, executionId: 'stale-execution' }, undefined, query), error => {
        assert.ok(error instanceof MissionBridgeError)
        assert.equal(participantResearchReadCorrection(error, valid, schema), null)
        return true
      })
    }
    const afterMaterialization = await bridge.hostSnapshot()
    assert.deepEqual((afterMaterialization.executive_orientation as JsonObject).scientific_context, initialOrientation.scientific_context)
    assert.equal((((afterMaterialization.current_state as JsonObject).mission as JsonObject).summary as JsonObject).scientific_context_id, null)

    await assert.rejects(
      () => bridge.executeParticipantFormalAttempt(
        { selected_bet_sha256: 'c'.repeat(64), correction_basis: null },
        binding, undefined, 'bridge-role1.formal-attempt',
      ),
      (error: unknown) => {
        assert.ok(error instanceof MissionBridgeError)
        assert.equal(
          error.exitCode,
          2,
          JSON.stringify({
            ownerErrors: error.ownerErrors,
            processDiagnostic: error.processDiagnostic,
          }),
        )
        assert.equal(error.terminationSignal, null)
        assert.deepEqual(
          error.ownerErrors.map((item) => (item as Record<string, unknown>).code),
          ['invalid_invocation'],
        )
        if (!installed) assert.match(String((error.ownerErrors[0] as JsonObject).message),
          /installed Host model profile validation failed|formal Attempt runtime differs from the executing release model profile/)
        return true
      },
    )

    assert.equal(
      fs.existsSync(path.join(runtimeDir, 'formal-attempt', 'attempt-journal.sqlite3')),
      installed !== null,
    )
    assert.deepEqual(
      fs.readdirSync(runtimeDir).filter((name) => name.startsWith('mission-bridge-')),
      [],
    )

    assert.equal((await bridge.originalParticipantOperation('bridge-role1.formal-attempt', binding)).state, 'no_committed_effects')

    // Drive the real private fork and worker-signal path in the already bound
    // synthetic participant. No caller-supplied field can grant publication.
    const sender = path.join(fixture.root, 'participant-files')
    fs.mkdirSync(sender, { mode: 0o700 })
    const source = path.join(sender, 'checked.bin')
    const bytes = Buffer.from([0, 255, 39, 121, 115])
    fs.writeFileSync(source, bytes)
    const pack = { operation: 'pack_files', paths: ['checked.bin'] }
    const refusal = new Error('pause closed admission')
    await assert.rejects(bridge.shareParticipantFiles(pack, binding, sender, 'bridge-pack.denied',
      undefined, undefined, async () => { throw refusal }), error => error === refusal)
    assert.equal((await bridge.originalParticipantOperation('bridge-pack.denied', binding)).state, 'no_committed_effects')
    const abort = new AbortController()
    await assert.rejects(bridge.shareParticipantFiles(pack, binding, sender, 'bridge-pack.cancelled',
      abort.signal, undefined, async (_commit, waiting) => {
        assert.ok(waiting)
        const withdrawn = new Promise<never>((_resolve, reject) =>
          waiting.addEventListener('abort', () => reject(waiting.reason), { once: true }))
        abort.abort('cancelled')
        return withdrawn
      }), MissionBridgeCancelledError)
    assert.equal((await bridge.originalParticipantOperation('bridge-pack.cancelled', binding)).state, 'no_committed_effects')
    const timings: OwnerOperationStageTimings[] = []
    let grants = 0
    const packed = await bridge.shareParticipantFiles(pack, binding, sender, 'bridge-pack.authorized',
      undefined, observed => { timings.push(observed) }, async commit => {
        grants++
        assert.equal((await bridge.participantOrientation(binding)).schema_version, orientation.schema_version)
        fs.unlinkSync(source)
        return commit()
      })
    assert.equal(grants, 1)
    assert.equal(packed.status, 'packed')
    assert.equal(timings[0]?.capture_cas?.calls, 1)
    assert.deepEqual(await bridge.shareParticipantFiles(pack, binding, sender, 'bridge-pack.authorized',
      undefined, undefined, async () => assert.fail('replay queued twice')), packed)
    const read = await bridge.shareParticipantFiles({ operation: 'unpack_files', destination: 'received',
      capture_handle: packed.capture_handle }, binding, sender, 'bridge-pack.receive')
    assert.equal(read.status, 'unpacked')
    assert.deepEqual(fs.readFileSync(path.join(sender, 'received', 'checked.bin')), bytes)
    assert.deepEqual(fs.readdirSync(runtimeDir).filter(name => name.startsWith('mission-bridge-')), [])

    // A writable source checkout cannot attest a release. Only the installed
    // case reaches the adapter whose filesystem protections this exercises.
    if (!installed) return
    const unsafeRuntimeDir = path.join(fixture.root, 'unsafe-runtime')
    const unsafeTarget = path.join(fixture.root, 'unsafe-input-target')
    const unsafeInputStages = path.join(
      unsafeRuntimeDir,
      'formal-attempt',
      'input-stages',
    )
    fs.mkdirSync(unsafeRuntimeDir, { mode: 0o700 })
    fs.mkdirSync(path.dirname(unsafeInputStages), { recursive: true })
    fs.mkdirSync(unsafeTarget)
    fs.symlinkSync(
      unsafeTarget,
      unsafeInputStages,
      process.platform === 'win32' ? 'junction' : 'dir',
    )
    const unsafeBridge = new PythonMissionBridge({ ...config, runtimeDir: unsafeRuntimeDir })
    try {
      await assert.rejects(
        () => unsafeBridge.executeParticipantFormalAttempt(
          { selected_bet_sha256: 'c'.repeat(64), correction_basis: null },
          binding, undefined, 'bridge-role1.unsafe-formal-attempt',
        ),
        (error: unknown) => {
          assert.ok(error instanceof MissionBridgeError)
          assert.deepEqual(
            error.ownerErrors.map((item) => (item as Record<string, unknown>).code),
            ['unsafe_path_component'],
          )
          assert.equal(error.processDiagnostic.responseError, null)
          return true
        },
      )
      assert.deepEqual(
        fs.readdirSync(unsafeRuntimeDir).filter((name) => name.startsWith('mission-bridge-')),
        [],
      )
    } finally {
      await unsafeBridge.close()
    }
  } catch (error) {
    if (error instanceof MissionBridgeError) error.message += `; ownerErrors=${JSON.stringify(error.ownerErrors)}; processDiagnostic=${JSON.stringify(error.processDiagnostic)}`
    throw error
  } finally {
    await bridge.close()
    fs.rmSync(fixture.root, { recursive: true, force: true })
  }
}

test('real TypeScript-to-Python Role1 formal bridge rejects an unbound release without creating an Attempt', async () => {
  await exerciseRole1FormalBridge()
})

test('real TypeScript-to-Python Role1 formal bridge uses the installed release and returns exact adapter failures', {
  skip: process.env.RH_MISSION_TEST_INSTALLED_RELEASE ? false : 'requires an immutable staging Host release',
}, async () => {
  await exerciseRole1FormalBridge(process.env.RH_MISSION_TEST_INSTALLED_RELEASE)
})

for (const boundary of ['runtimeReady', 'writeRequest'] as const) {
  test(`Python bridge rechecks a late finalizer failure after ${boundary} without blocking exact recovery`, async () => {
    const fixture = bridgeFixture(`rh-mission-bridge-dispatch-${boundary}-`)
    const fatal = new Error(`fixture finalizer failed during ${boundary}`)
    const dispatched: string[] = []
    let writes = 0
    let releaseRuntime!: () => void
    const runtimeReady = new Promise<void>((resolve) => { releaseRuntime = resolve })
    const recovered = { fixture: 'exact recovery readback' }
    const bridge = new PythonMissionBridge(fixture.config, async (_executable, args) => {
      const input = JSON.parse(fs.readFileSync(args[args.indexOf('--request') + 1]!, 'utf8')) as { action: string }
      dispatched.push(input.action)
      assert.equal(input.action, 'reconstruct', 'failed non-recovery dispatch must never reach the runner')
      writeResponse(args, ownerEnvelope(recovered))
      return { exitCode: 0, terminationSignal: null, stdout: '', stderr: '', stderrTruncated: false }
    }, async (requestPath, encoded) => {
      writes += 1
      await fs.promises.writeFile(requestPath, encoded, { encoding: 'utf8', flag: 'wx', mode: 0o600 })
      if (boundary === 'writeRequest') access.nonSourceBackgroundFailure = fatal
    })
    const access = bridge as unknown as {
      nonSourceBackgroundFailure: Error | null
      invokeOnce(action: string, payload: JsonObject, signal: AbortSignal, forceSignal: AbortSignal,
        warningObserver?: undefined, runtimeReady?: Promise<void>): Promise<JsonObject>
    }
    const ordinary = new AbortController()
    const force = new AbortController()
    try {
      const pending = access.invokeOnce('execute_semantic_operation', {}, ordinary.signal, force.signal,
        undefined, boundary === 'runtimeReady' ? runtimeReady : Promise.resolve())
      const rejected = assert.rejects(pending, (error: unknown) => error === fatal)
      if (boundary === 'runtimeReady') {
        assert.equal(writes, 0)
        assert.deepEqual(dispatched, [])
        access.nonSourceBackgroundFailure = fatal
        releaseRuntime()
      }
      await rejected
      assert.equal(writes, boundary === 'runtimeReady' ? 0 : 1)
      assert.deepEqual(dispatched, [])
      assert.deepEqual(await fs.promises.readdir(fixture.config.runtimeDir), [])
      assert.deepEqual(await access.invokeOnce('reconstruct', {}, ordinary.signal, force.signal), recovered)
      assert.deepEqual(dispatched, ['reconstruct'])
      assert.equal(writes, boundary === 'runtimeReady' ? 1 : 2)
      assert.deepEqual(await fs.promises.readdir(fixture.config.runtimeDir), [])
      assert.throws(() => bridge.assertHealthy(), (error: unknown) => error === fatal)
    } finally {
      releaseRuntime()
      try { await assert.rejects(bridge.close(), (error: unknown) => error === fatal) }
      finally { await fs.promises.rm(fixture.root, { recursive: true, force: true }) }
    }
  })
}

test('checkpoint finalizer notification removes its collected lifetime before observer containment cancellation', async () => {
  const fixture = bridgeFixture('rh-mission-bridge-finalizer-reentry-')
  const bridge = new PythonMissionBridge(fixture.config)
  const access = bridge as unknown as {
    invokeOnce(...args: unknown[]): Promise<JsonObject>
    activeInvocations: Set<unknown>
    finalizerNotifications: Set<Promise<void>>
  }
  let releaseLifetime!: () => void
  const lifetime = new Promise<void>((resolve) => { releaseLifetime = resolve })
  let observerEntered = false
  let observerCompleted = false
  const result: JsonObject = { status: 'completed', operation: 'checkpoint', result: { checkpoint_id: 'fixture.checkpoint' } }
  // Isolate the actual invocation-lifetime owner from file/worker I/O. Its
  // retained-child and notification callbacks are the implementation seams
  // under test; the fake does not pretend to establish a durable checkpoint.
  access.invokeOnce = async (...args) => {
    await (args[5] as Promise<void>)
    const retainUntil = args[9] as (pending: Promise<unknown>) => void
    const markAcquired = args[10] as () => void
    const notifyAfterLifetime = args[11] as (notify: () => Promise<void>) => void
    retainUntil(lifetime)
    markAcquired()
    notifyAfterLifetime(async () => {
      observerEntered = true
      assert.equal(access.activeInvocations.size, 0, 'the observer must not await its own retained invocation')
      await bridge.cancelOutstanding('explicit_force_stop')
      observerCompleted = true
    })
    return result
  }
  try {
    assert.equal(await bridge.executeSemanticOperation({
      schema_version: 'mathematical_research.mission_semantic_request.v1', operation: 'checkpoint', input: {},
    }, { rootThreadId: 'thread.source', executiveEpochId: 'epoch.source' }), result)
    assert.equal(access.activeInvocations.size, 1)
    assert.equal(observerEntered, false)
    releaseLifetime()
    await Promise.all([...access.finalizerNotifications])
    assert.equal(observerEntered, true)
    assert.equal(observerCompleted, true)
    assert.equal(access.activeInvocations.size, 0)
    assert.doesNotThrow(() => bridge.assertHealthy())
  } finally {
    releaseLifetime()
    await Promise.allSettled([...access.finalizerNotifications])
    try { await bridge.close() }
    finally { await fs.promises.rm(fixture.root, { recursive: true, force: true }) }
  }
})

test('Python bridge has no hidden deadline beyond the former 120 second boundary', async () => {
  const fixture = bridgeFixture('rh-mission-bridge-slow-')
  let release!: () => void
  const gate = new Promise<void>((resolve) => {
    release = resolve
  })
  let simulatedElapsedMs = 0
  let started!: () => void
  const didStart = new Promise<void>((resolve) => {
    started = resolve
  })
  const bridge = new PythonMissionBridge(fixture.config, async (_executable, args, options) => {
    started()
    assert.equal('timeout' in options, false)
    await gate
    assert.equal(simulatedElapsedMs, 120_001)
    writeResponse(args, ownerEnvelope({ reconstructed: true }))
    return { exitCode: 0, terminationSignal: null, stdout: '', stderr: '', stderrTruncated: false }
  })

  const pending = bridge.reconstruct()
  await didStart
  simulatedElapsedMs = 120_001
  release()

  assert.deepEqual(await pending, { reconstructed: true })
  assert.deepEqual(fs.readdirSync(fixture.config.runtimeDir), [])
})

test('Python bridge transports request, response, and streamed stdout beyond four MiB', async () => {
  const fixture = bridgeFixture('rh-mission-bridge-large-')
  const large = 'semantic-content:' + 'x'.repeat(5 * 1024 * 1024)
  const helperPath = path.join(fixture.config.repoRoot, 'bridge-helper.cjs')
  fs.writeFileSync(
    helperPath,
    [
      "const fs = require('node:fs')",
      'const args = process.argv.slice(2)',
      "const requestPath = args[args.indexOf('--request') + 1]",
      "const responsePath = args[args.indexOf('--response') + 1]",
      'if (fs.statSync(requestPath).size <= 4 * 1024 * 1024) process.exit(2)',
      "const large = 'semantic-content:' + 'x'.repeat(5 * 1024 * 1024)",
      `const envelope = ${JSON.stringify(ownerEnvelope({}))}`,
      "envelope.data = { status: 'completed', result: { content: large } }",
      "fs.writeFileSync(responsePath, JSON.stringify(envelope), { encoding: 'utf8', flag: 'wx', mode: 0o600 })",
      "process.stdout.write('o'.repeat(5 * 1024 * 1024))",
      "process.stderr.write('e'.repeat(5 * 1024 * 1024))",
    ].join('\n'),
  )
  const bridge = new PythonMissionBridge({
    ...fixture.config,
    pythonPath: process.execPath,
    missionScriptPath: helperPath,
  }, defaultCommandRunner)

  const result = await bridge.executeSemanticOperation(
    { operation: 'retrieve', input: { query: large } },
    {
      rootThreadId: 'thread.root',
      executiveEpochId: 'epoch.root',
    },
  )

  assert.equal((result.result as Record<string, unknown>).content, large)
  assert.deepEqual(fs.readdirSync(fixture.config.runtimeDir), [])
})

test('Python bridge preserves a bounded stderr tail and exact nonzero exit', async () => {
  const fixture = bridgeFixture('rh-mission-bridge-stderr-')
  const helperPath = path.join(fixture.config.repoRoot, 'bridge-helper.cjs')
  fs.writeFileSync(
    helperPath,
    "process.stderr.write('x'.repeat(40 * 1024) + ':stderr-tail-sentinel'); process.exit(23)\n",
  )
  const bridge = new PythonMissionBridge({
    ...fixture.config,
    pythonPath: process.execPath,
    missionScriptPath: helperPath,
  }, defaultCommandRunner)

  await assert.rejects(
    () => bridge.reconstruct(),
    (error: unknown) => {
      assert.ok(error instanceof MissionBridgeError)
      assert.equal(error.exitCode, 23)
      assert.equal(error.terminationSignal, null)
      assert.equal(error.processDiagnostic.stderrTruncated, true)
      assert.ok(error.processDiagnostic.stderrTail.length <= 32 * 1024)
      assert.match(error.processDiagnostic.stderrTail, /:stderr-tail-sentinel$/)
      assert.deepEqual(error.ownerErrors, [])
      return true
    },
  )
})

test(
  'Python bridge preserves the exact process termination signal',
  { skip: process.platform === 'win32' },
  async () => {
    const fixture = bridgeFixture('rh-mission-bridge-signal-')
    const helperPath = path.join(fixture.config.repoRoot, 'bridge-helper.cjs')
    fs.writeFileSync(
      helperPath,
      "process.stderr.write('signal-sentinel'); process.kill(process.pid, 'SIGTERM')\n",
    )
    const bridge = new PythonMissionBridge({
      ...fixture.config,
      pythonPath: process.execPath,
      missionScriptPath: helperPath,
    }, defaultCommandRunner)

    await assert.rejects(
      () => bridge.reconstruct(),
      (error: unknown) => {
        assert.ok(error instanceof MissionBridgeError)
        assert.equal(error.exitCode, null)
        assert.equal(error.terminationSignal, 'SIGTERM')
        assert.equal(error.processDiagnostic.stderrTail, 'signal-sentinel')
        return true
      },
    )
  },
)

test('Python bridge explicit cancellation terminates and drains every outstanding owner process', async () => {
  const fixture = bridgeFixture('rh-mission-bridge-cancel-')
  let started!: () => void
  const didStart = new Promise<void>((resolve) => {
    started = resolve
  })
  const bridge = new PythonMissionBridge(fixture.config, async (_executable, _args, options) => {
    started()
    await new Promise<void>((resolve) => {
      options.signal.addEventListener('abort', () => resolve(), { once: true })
    })
    return { exitCode: 1, terminationSignal: null, stdout: '', stderr: '', stderrTruncated: false }
  })

  const pending = bridge.reconstruct()
  const rejected = assert.rejects(pending, MissionBridgeCancelledError)
  await didStart
  await bridge.cancelOutstanding('operator_stop')
  await rejected
  assert.deepEqual(fs.readdirSync(fixture.config.runtimeDir), [])
})

test('Python bridge force cancellation escalates an outstanding graceful cancellation', async () => {
  const fixture = bridgeFixture('rh-mission-bridge-force-escalation-')
  let started!: () => void
  const didStart = new Promise<void>((resolve) => {
    started = resolve
  })
  let cancelled!: () => void
  const didCancel = new Promise<void>((resolve) => {
    cancelled = resolve
  })
  let forced!: () => void
  const didForce = new Promise<void>((resolve) => {
    forced = resolve
  })
  const bridge = new PythonMissionBridge(fixture.config, async (_executable, _args, options) => {
    started()
    options.signal.addEventListener('abort', cancelled, { once: true })
    await new Promise<void>((resolve) => {
      options.forceSignal.addEventListener('abort', () => {
        forced()
        resolve()
      }, { once: true })
    })
    return { exitCode: 1, terminationSignal: null, stdout: '', stderr: '', stderrTruncated: false }
  })

  const pending = bridge.reconstruct()
  const rejected = assert.rejects(pending, (error: unknown) => {
    assert.ok(error instanceof MissionBridgeCancelledError)
    assert.equal(error.reason, 'explicit_force_stop')
    return true
  })
  await didStart
  const graceful = bridge.cancelOutstanding('operator_stop')
  await didCancel
  const force = bridge.cancelOutstanding('explicit_force_stop')
  await didForce
  await Promise.all([graceful, force, rejected])
  assert.deepEqual(fs.readdirSync(fixture.config.runtimeDir), [])
})

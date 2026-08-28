import assert from 'node:assert/strict'
import { spawnSync } from 'node:child_process'
import fs from 'node:fs'
import os from 'node:os'
import path from 'node:path'
import test from 'node:test'
import { fileURLToPath } from 'node:url'

import {
  MissionBridgeCancelledError,
  MissionBridgeError,
  PythonMissionBridge,
  type BridgeCommandRunner,
  type MissionBridgeConfig,
} from './mission-bridge.js'

const SOURCE_REPO_ROOT = path.resolve(
  path.dirname(fileURLToPath(import.meta.url)),
  '../../../../..',
)

function resolvePythonExecutable(): string {
  const completed = spawnSync(
    'python',
    ['-c', 'import sys; print(sys.executable)'],
    { cwd: SOURCE_REPO_ROOT, encoding: 'utf8', windowsHide: true },
  )
  assert.equal(completed.status, 0, completed.stderr)
  const executable = completed.stdout.trim()
  assert.equal(path.isAbsolute(executable), true)
  return executable
}

function initializeRealMissionWorkspace(
  pythonPath: string,
  workspaceRoot: string,
  projectId: string,
  missionId: string,
  releaseSha: string,
): void {
  const code = [
    'import sys',
    'from pathlib import Path',
    'repo=Path(sys.argv[1])',
    'workspace=Path(sys.argv[2])',
    'project_id=sys.argv[3]',
    'mission_id=sys.argv[4]',
    'release_sha=sys.argv[5]',
    "research_root=repo/'systems'/'mathematical_research'/'packages'/'research_core'",
    "test_root=research_root/'tests'",
    "wc_packages=repo/'systems'/'workstation_control'/'packages'",
    'sys.path[:0]=[str(research_root),str(test_root),str(wc_packages)]',
    'from research_core.canonical_snapshot import load_canonical_snapshot',
    'from research_core.mission_interface import MissionInterface',
    'from test_mission_interface_direct import _direct_genesis_fixture',
    'loaded=load_canonical_snapshot(repo, source_commit=release_sha)',
    "assert loaded.ok and loaded.value is not None, loaded.failure",
    'MissionInterface.initialize_from_owner(',
    ' workspace, project_id=project_id, mission_id=mission_id,',
    ' canonical_snapshot=loaded.value,',
    ' genesis_seed=_direct_genesis_fixture(project_id=project_id, mission_id=mission_id),',
    " owner_command_id='mission-bridge-cross-language.bootstrap',",
    ')',
  ].join('\n')
  const completed = spawnSync(
    pythonPath,
    ['-c', code, SOURCE_REPO_ROOT, workspaceRoot, projectId, missionId, releaseSha],
    {
      cwd: SOURCE_REPO_ROOT,
      encoding: 'utf8',
      windowsHide: true,
      env: { ...process.env, PYTHONUTF8: '1', PYTHONDONTWRITEBYTECODE: '1' },
    },
  )
  assert.equal(completed.status, 0, completed.stderr)
}

function ownerEnvelope(data: Record<string, unknown>): Record<string, unknown> {
  return {
    schema_version: 'tool_result.v1',
    tool_id: 'tool.mathematical_research.rh_mission',
    status: 'ok',
    verb: 'host-bridge',
    summary: 'ok',
    data,
    warnings: [],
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

test('Python bridge invokes only host-bridge through an exact shell-free JSON-file command', async () => {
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
    binding: {
      project_id: 'project.rh',
      mission_id: 'mission.rh',
    },
    payload: {},
  })

  capturedRequest = undefined
  await bridge.authorizeExecutiveEpoch()
  assert.deepEqual(capturedRequest, {
    schema_version: 'mathematical_research.mission_host_bridge_request.v1',
    action: 'authorize_executive_epoch',
    binding: {
      project_id: 'project.rh',
      mission_id: 'mission.rh',
    },
    payload: {},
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

test('real TypeScript-to-Python formal bridge accepts an install-shaped release and returns owner failures', async () => {
  const fixture = bridgeFixture('rh-mission-bridge-cross-language-')
  const releaseSha = 'a'.repeat(40)
  const releaseRoot = path.join(fixture.root, releaseSha)
  const runtimeDir = path.join(fixture.root, 'real-runtime')
  const codexHome = path.join(fixture.root, 'real-codex-home')
  const missionWorkspaceRoot = path.join(fixture.root, 'real-workspace')
  const goalWorkspaceRoot = path.join(fixture.root, 'goal-workspace')
  const projectId = 'project.rh.bridge'
  const missionId = 'mission.rh.bridge'
  const pythonPath = resolvePythonExecutable()
  fs.mkdirSync(releaseRoot)
  fs.mkdirSync(runtimeDir)
  fs.mkdirSync(codexHome)
  fs.mkdirSync(goalWorkspaceRoot)
  const modelCatalogRelative = path.join(
    'systems',
    'workstation_control',
    'services',
    'rh-mission-host',
    'assets',
    'codex-model-catalog.0.149.1.json',
  )
  const modelCatalogPath = path.join(releaseRoot, modelCatalogRelative)
  fs.mkdirSync(path.dirname(modelCatalogPath), { recursive: true })
  fs.copyFileSync(path.join(SOURCE_REPO_ROOT, modelCatalogRelative), modelCatalogPath)
  fs.writeFileSync(
    path.join(releaseRoot, '.vector-mosaic-rh-mission-release.json'),
    JSON.stringify({
      schema_version: 'wc.rh_mission_host_release.v1',
      release_sha: releaseSha,
      bundle_sha256: '7'.repeat(64),
      bundle_size: 4096,
      node_version: process.version,
      pnpm_version: '10.16.1',
      codex_version: 'codex-cli 0.149.1',
      service_package: '@workstation-control/rh-mission-host',
    }),
  )
  const packageDirectory = path.join(releaseRoot, 'node_modules', 'package')
  fs.mkdirSync(packageDirectory, { recursive: true })
  fs.writeFileSync(path.join(packageDirectory, 'index.js'), 'export default true\n')
  fs.symlinkSync(
    packageDirectory,
    path.join(releaseRoot, 'node_modules', '.linked-package'),
    process.platform === 'win32' ? 'junction' : 'dir',
  )
  initializeRealMissionWorkspace(
    pythonPath,
    missionWorkspaceRoot,
    projectId,
    missionId,
    releaseSha,
  )
  const config: MissionBridgeConfig = {
    ...fixture.config,
    repoRoot: releaseRoot,
    releaseSha,
    missionWorkspaceRoot,
    runtimeDir,
    codexHome,
    pythonPath,
    codexCliPath: process.execPath,
    missionScriptPath: path.join(SOURCE_REPO_ROOT, 'scripts', 'tools', 'rh_mission.py'),
    projectId,
    missionId,
  }
  const bridge = new PythonMissionBridge(config)
  const authorized = await bridge.authorizeExecutiveEpoch()
  const executiveEpochId = String(authorized.executive_epoch_id)
  const rootThreadId = 'thread.rh.bridge'
  await bridge.bindExecutiveEpoch({
    executiveEpochId,
    rootThreadId,
    workspaceRoot: goalWorkspaceRoot,
  })

  await assert.rejects(
    () => bridge.executeFormalAttempt(
      { selected_bet_sha256: 'c'.repeat(64), correction_basis: null },
      { executiveEpochId, rootThreadId },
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
      return true
    },
  )

  assert.equal(
    fs.existsSync(path.join(runtimeDir, 'formal-attempt', 'attempt-journal.sqlite3')),
    true,
  )
  assert.deepEqual(
    fs.readdirSync(runtimeDir).filter((name) => name.startsWith('mission-bridge-')),
    [],
  )

  const unsafeRuntimeDir = path.join(fixture.root, 'unsafe-runtime')
  const unsafeTarget = path.join(fixture.root, 'unsafe-input-target')
  const unsafeInputStages = path.join(
    unsafeRuntimeDir,
    'formal-attempt',
    'input-stages',
  )
  fs.mkdirSync(path.dirname(unsafeInputStages), { recursive: true })
  fs.mkdirSync(unsafeTarget)
  fs.symlinkSync(
    unsafeTarget,
    unsafeInputStages,
    process.platform === 'win32' ? 'junction' : 'dir',
  )
  const unsafeBridge = new PythonMissionBridge({ ...config, runtimeDir: unsafeRuntimeDir })
  await assert.rejects(
    () => unsafeBridge.executeFormalAttempt(
      { selected_bet_sha256: 'c'.repeat(64), correction_basis: null },
      { executiveEpochId, rootThreadId },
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
  })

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
  })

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
    })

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

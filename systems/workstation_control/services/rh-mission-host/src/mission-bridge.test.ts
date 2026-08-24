import assert from 'node:assert/strict'
import fs from 'node:fs'
import os from 'node:os'
import path from 'node:path'
import test from 'node:test'

import {
  MissionBridgeCancelledError,
  PythonMissionBridge,
  type BridgeCommandRunner,
  type MissionBridgeConfig,
} from './mission-bridge.js'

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
    assert.deepEqual(options.env, { PYTHONUTF8: '1', PYTHONDONTWRITEBYTECODE: '1' })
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
      stdout: '',
      stderr: '',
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
      return { exitCode: 0, stdout: '', stderr: '' }
    },
  )

  await assert.rejects(() => bridge.reconstruct(), /wrong closed result envelope/)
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
    return { exitCode: 0, stdout: '', stderr: '' }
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
    return { exitCode: 1, stdout: '', stderr: '' }
  })

  const pending = bridge.reconstruct()
  const rejected = assert.rejects(pending, MissionBridgeCancelledError)
  await didStart
  await bridge.cancelOutstanding('operator_stop')
  await rejected
  assert.deepEqual(fs.readdirSync(fixture.config.runtimeDir), [])
})

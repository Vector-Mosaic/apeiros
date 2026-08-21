import assert from 'node:assert/strict'
import fs from 'node:fs'
import os from 'node:os'
import path from 'node:path'
import test from 'node:test'

import { PythonMissionBridge, type BridgeCommandRunner } from './mission-bridge.js'

test('Python bridge invokes only host-bridge through an exact shell-free JSON-file command', async () => {
  const root = fs.mkdtempSync(path.join(os.tmpdir(), 'rh-mission-bridge-'))
  const runtimeDir = path.join(root, 'runtime')
  fs.mkdirSync(runtimeDir)
  const repoRoot = path.join(root, 'release')
  const workspaceRoot = path.join(root, 'workspace')
  fs.mkdirSync(repoRoot)
  fs.mkdirSync(workspaceRoot)
  const pythonPath = path.join(root, 'python')
  const missionScriptPath = path.join(repoRoot, 'scripts', 'tools', 'rh_mission.py')
  let capturedRequest: unknown

  const runner: BridgeCommandRunner = async (executable, args, options) => {
    assert.equal(executable, pythonPath)
    assert.equal(options.shell, false)
    assert.equal(options.cwd, repoRoot)
    assert.deepEqual(options.env, { PYTHONUTF8: '1', PYTHONDONTWRITEBYTECODE: '1' })
    assert.deepEqual(args.slice(0, 2), [missionScriptPath, 'host-bridge'])
    assert.equal(args.includes('usage'), false)
    assert.equal(args.includes('capabilities'), false)
    const requestPath = args[args.indexOf('--request') + 1]
    capturedRequest = JSON.parse(fs.readFileSync(requestPath, 'utf8'))
    return {
      exitCode: 0,
      stdout: JSON.stringify({
        schema_version: 'tool_result.v1',
        tool_id: 'tool.mathematical_research.rh_mission',
        status: 'ok',
        verb: 'host-bridge',
        summary: 'ok',
        data: { accepted: true },
        warnings: [],
        errors: [],
      }),
      stderr: '',
    }
  }

  const bridge = new PythonMissionBridge(
    {
      repoRoot,
      missionWorkspaceRoot: workspaceRoot,
      runtimeDir,
      pythonPath,
      missionScriptPath,
      projectId: 'project.rh',
      missionId: 'mission.rh',
      bridgeTimeoutMs: 1_000,
    },
    runner,
  )
  const request = {
    schema_version: 'mathematical_research.mission_semantic_request.v1',
    operation: 'orient',
    input: {},
  }
  const result = await bridge.executeSemanticOperation(request, {
    role: 'predecessor',
    rootThreadId: 'thread.root',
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
        role: 'predecessor',
        rootThreadId: 'thread.root',
      },
    },
  })

  capturedRequest = undefined
  await bridge.openExecutiveEpoch({
    role: 'fresh_successor',
    openingDisposition: 'undecided',
    rootThreadId: 'thread.successor',
    objective: 'Advance RH.',
    wallClockMs: 21_600_000,
    maxConcurrentSubagents: 2,
    workspaceRoot,
  })
  assert.deepEqual(capturedRequest, {
    schema_version: 'mathematical_research.mission_host_bridge_request.v1',
    action: 'open_executive_epoch',
    binding: {
      project_id: 'project.rh',
      mission_id: 'mission.rh',
    },
    payload: {
      role: 'fresh_successor',
      openingDisposition: 'undecided',
      rootThreadId: 'thread.successor',
      objective: 'Advance RH.',
      wallClockMs: 21_600_000,
      maxConcurrentSubagents: 2,
      workspaceRoot,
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
      missionWorkspaceRoot: root,
      runtimeDir: path.join(root, 'runtime'),
      pythonPath: path.join(root, 'python'),
      missionScriptPath: path.join(root, 'rh_mission.py'),
      projectId: 'project.rh',
      missionId: 'mission.rh',
      bridgeTimeoutMs: 1_000,
    },
    async () => ({ exitCode: 0, stdout: JSON.stringify({ status: 'ok' }), stderr: '' }),
  )

  await assert.rejects(() => bridge.reconstruct('host'), /wrong closed result envelope/)
})

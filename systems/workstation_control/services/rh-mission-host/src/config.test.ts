import assert from 'node:assert/strict'
import { spawnSync } from 'node:child_process'
import { createHash } from 'node:crypto'
import fs from 'node:fs'
import os from 'node:os'
import path from 'node:path'
import test from 'node:test'
import { fileURLToPath } from 'node:url'

import {
  PROVISIONAL_V1_PREDECESSOR_RELEASE_SHA,
  PROVISIONAL_V2_PREDECESSOR_RELEASE_SHA,
  acquireRuntimeLock,
  qualificationIdForRelease,
  readMissionHostConfig,
  readMissionHostConfigFromEnvironment,
  sha256CanonicalJson,
  verifyCompatiblePredecessorRelease,
  verifyCompatibleReleaseTransition,
  verifyPinnedRelease,
  type MissionHostPathOverrides,
} from './config.js'
import {
  HOST_STATE_SCHEMA_VERSION,
  JsonMissionHostStateStore,
} from './mission-host.js'

const RELEASE_SHA = 'a'.repeat(40)
const PREDECESSOR_RELEASE_SHA = PROVISIONAL_V2_PREDECESSOR_RELEASE_SHA
const HISTORICAL_PREDECESSOR_RELEASE_SHA = PROVISIONAL_V1_PREDECESSOR_RELEASE_SHA
const CONTRACT_SHA = 'b'.repeat(64)
const OBJECTIVE =
  'Advance the current Riemann Hypothesis frontier by selecting the highest-value mathematically credible route, obtaining exactly one constructive and one hostile independent native analysis, preserving and interpreting both, synthesizing the resulting Strategy, and committing a truthful Continuation Checkpoint.'
const REPO_ROOT = path.resolve(path.dirname(fileURLToPath(import.meta.url)), '..', '..', '..', '..', '..')

function sha256File(pathValue: string): string {
  return createHash('sha256').update(fs.readFileSync(pathValue)).digest('hex')
}

function runtimeContract(): Record<string, unknown> {
  return {
    schema_version: 'mathematical_research.rh_autonomous_mission_runtime.v1',
    profile_id: 'rh.autonomous_mission.runtime.remote-host.v1',
    project_id: 'project.riemann_hypothesis',
    objective: OBJECTIVE,
    resource_limits: {
      token_budget: 200000,
      wall_clock_ms: 21600000,
      max_concurrent_subagents: 2,
      max_completed_epochs: 2,
      poll_interval_ms: 2000,
      bridge_timeout_ms: 120000,
    },
    delegation: {
      required_native_roles: ['constructive', 'hostile'],
      required_count: 2,
      capture_assignment_and_output_before_completion: true,
    },
    successor: {
      fresh_workspace: true,
      predecessor_transcript_supplied: false,
      predecessor_workspace_supplied: false,
      allowed_dispositions: ['adopt', 'revise', 'stop'],
      acceptance_disposition: 'revise',
    },
    mission_tools: [
      'orient',
      'retrieve',
      'record_strategy',
      'record_context',
      'interpret_material',
      'checkpoint',
    ],
    disabled_mcp_server_names: [],
    synthetic_disabled_mcp_server_names: [],
    cognitive_policy_ref: 'systems/mathematical_research/contracts/rh_cognitive_execution_policy.v1.json',
    effects: { mission_state: 'noncanonical', canonical_rh: 'none', public: 'none' },
  }
}

type Fixture = {
  root: string
  repoRoot: string
  overrides: MissionHostPathOverrides
  entrypointPath: string
  runtimeContractPath: string
  projectionPath: string
  releaseRecordPath: string
}

function fixture(): Fixture {
  const root = fs.mkdtempSync(path.join(os.tmpdir(), 'rh-mission-config-'))
  const repoRoot = path.join(root, RELEASE_SHA)
  const workspaceRoot = path.join(root, 'projects', 'mission.rh')
  const goalsRoot = path.join(root, 'goals')
  const runtimeDir = path.join(root, 'runtime', 'mission.rh')
  const lockPath = path.join(root, 'run', 'runtime.lock')
  const missionScriptPath = path.join(repoRoot, 'scripts', 'tools', 'rh_mission.py')
  const entrypointPath = path.join(
    repoRoot,
    'systems',
    'workstation_control',
    'services',
    'rh-mission-host',
    'dist',
    'main.js',
  )
  const runtimeContractPath = path.join(
    repoRoot,
    'systems',
    'mathematical_research',
    'contracts',
    'rh_autonomous_mission_runtime.v1.json',
  )
  const missionSeedPath = path.join(
    repoRoot,
    'systems',
    'mathematical_research',
    'contracts',
    'rh_autonomous_mission_seed.v1.json',
  )
  const cognitivePolicyPath = path.join(
    repoRoot,
    'systems',
    'mathematical_research',
    'contracts',
    'rh_cognitive_execution_policy.v1.json',
  )
  const projectionPath = path.join(repoRoot, '.vector-mosaic-rh-mission-model-projection.json')
  const releaseRecordPath = path.join(repoRoot, '.vector-mosaic-rh-mission-release.json')
  const pythonPath = path.join(root, 'python3')
  const codexCliPath = path.join(root, 'codex')
  fs.mkdirSync(path.dirname(missionScriptPath), { recursive: true })
  fs.mkdirSync(path.dirname(entrypointPath), { recursive: true })
  fs.mkdirSync(path.dirname(runtimeContractPath), { recursive: true })
  fs.mkdirSync(workspaceRoot, { recursive: true })
  fs.writeFileSync(missionScriptPath, '# owner bridge\n')
  fs.writeFileSync(entrypointPath, '// service entrypoint\n')
  fs.writeFileSync(pythonPath, '')
  fs.writeFileSync(codexCliPath, '')
  fs.writeFileSync(runtimeContractPath, `${JSON.stringify(runtimeContract(), null, 2)}\n`)
  fs.writeFileSync(missionSeedPath, '{"schema_version":6,"kind":"research_mission_bundle"}\n')
  fs.copyFileSync(
    path.join(
      REPO_ROOT,
      'systems',
      'mathematical_research',
      'contracts',
      'rh_cognitive_execution_policy.v1.json',
    ),
    cognitivePolicyPath,
  )

  const inputSchema = { type: 'object', additionalProperties: false }
  const resultSchemas = Object.fromEntries(
    [
      'orient',
      'retrieve',
      'record_strategy',
      'record_context',
      'interpret_material',
      'checkpoint',
    ].map((operation) => [operation, { type: 'object', title: `${operation} result` }]),
  )
  const projection = {
    schema_version: 'mathematical_research.mission_model_projection.v1',
    contract_schema_version: 'mathematical_research.mission_operation_contract.v1',
    contract_sha256: CONTRACT_SHA,
    input_schema_sha256: sha256CanonicalJson(inputSchema),
    allowed_operations: [
      'orient',
      'retrieve',
      'record_strategy',
      'record_context',
      'interpret_material',
      'checkpoint',
    ],
    input_schema: inputSchema,
    result_schemas: resultSchemas,
  }
  fs.writeFileSync(projectionPath, JSON.stringify(projection))
  fs.writeFileSync(
    releaseRecordPath,
    JSON.stringify({
      schema_version: 'wc.rh_mission_host_release.v1',
      release_sha: RELEASE_SHA,
      bundle_sha256: 'c'.repeat(64),
      bundle_size: 1024,
      node_version: 'v24.0.0',
      pnpm_version: '10.0.0',
      codex_version: '0.144.1',
      service_package: '@workstation-control/rh-mission-host',
      entrypoint_sha256: sha256File(entrypointPath),
      model_projection_path: '.vector-mosaic-rh-mission-model-projection.json',
      model_projection_sha256: sha256File(projectionPath),
      mission_seed_path:
        'systems/mathematical_research/contracts/rh_autonomous_mission_seed.v1.json',
      mission_seed_sha256: sha256File(missionSeedPath),
      operation_contract_sha256: CONTRACT_SHA,
      runtime_contract_path:
        'systems/mathematical_research/contracts/rh_autonomous_mission_runtime.v1.json',
      runtime_contract_sha256: sha256File(runtimeContractPath),
    }),
  )

  return {
    root,
    repoRoot,
    entrypointPath,
    runtimeContractPath,
    projectionPath,
    releaseRecordPath,
    overrides: {
      repoRoot,
      missionWorkspaceRoot: workspaceRoot,
      goalsRoot,
      runtimeDir,
      lockPath,
      pythonPath,
      codexCliPath,
    },
  }
}

function predecessorSibling(
  built: Fixture,
  releaseSha: string,
  mutate?: (root: string, record: Record<string, unknown>) => void,
): string {
  const predecessorRoot = path.join(built.root, releaseSha)
  fs.cpSync(built.repoRoot, predecessorRoot, { recursive: true, errorOnExist: true })
  const recordPath = path.join(predecessorRoot, '.vector-mosaic-rh-mission-release.json')
  const record = JSON.parse(fs.readFileSync(recordPath, 'utf8')) as Record<string, unknown>
  record.release_sha = releaseSha
  record.bundle_sha256 = releaseSha[0]!.repeat(64)
  record.bundle_size = 2048
  const entrypointPath = path.join(
    predecessorRoot,
    'systems',
    'workstation_control',
    'services',
    'rh-mission-host',
    'dist',
    'main.js',
  )
  fs.appendFileSync(entrypointPath, '// predecessor implementation\n')
  record.entrypoint_sha256 = sha256File(entrypointPath)
  mutate?.(predecessorRoot, record)
  fs.writeFileSync(recordPath, JSON.stringify(record))
  return predecessorRoot
}

test('config consumes the closed owner runtime contract and root-owned release record', () => {
  const built = fixture()
  const config = readMissionHostConfig('mission.rh', built.overrides)

  assert.equal(config.repoRoot, built.repoRoot)
  assert.equal(config.serviceEntrypointPath, built.entrypointPath)
  assert.equal(config.runtimeContractPath, built.runtimeContractPath)
  assert.equal(config.projectId, 'project.riemann_hypothesis')
  assert.equal(config.objective, OBJECTIVE)
  assert.equal(config.tokenBudget, 200000)
  assert.equal(config.wallClockMs, 21600000)
  assert.equal(config.maxConcurrentSubagents, 2)
  assert.equal(config.maxCompletedEpochs, 2)
  assert.equal(config.expectedModelProvider, 'openai')
  assert.equal(config.expectedModel, 'gpt-5.6-sol')
  assert.equal(config.reasoningEffort, 'ultra')
  assert.equal(
    config.missionModelProjection.contractSchemaVersion,
    'mathematical_research.mission_operation_contract.v1',
  )
  assert.deepEqual(Object.keys(config.missionModelProjection.resultSchemas), [
    'orient',
    'retrieve',
    'record_strategy',
    'record_context',
    'interpret_material',
    'checkpoint',
  ])
  assert.match(config.qualificationId, /^qualification\.rh-mission\.[0-9a-f]{32}$/)
  assert.equal(config.permissionProfileId.startsWith(`rh-mission-linux-${RELEASE_SHA}-`), true)
  assert.doesNotThrow(() => verifyPinnedRelease(config))

  fs.appendFileSync(built.entrypointPath, '// drift\n')
  assert.throws(() => verifyPinnedRelease(config), /release verification changed/)
})

test('production launch consumes only the dispatcher mission identity and exact paths', () => {
  const built = fixture()
  const env: NodeJS.ProcessEnv = {
    RH_MISSION_HOST_MISSION_ID: 'mission.rh',
    RH_MISSION_HOST_RELEASE_COMMIT: RELEASE_SHA,
    RH_MISSION_HOST_REPO_ROOT: built.repoRoot,
    RH_MISSION_HOST_WORKSPACE_ROOT: built.overrides.missionWorkspaceRoot,
    RH_MISSION_HOST_RUNTIME_DIR: built.overrides.runtimeDir,
    RH_MISSION_RUNTIME_LOCK: built.overrides.lockPath,
    RH_MISSION_HOST_RELEASE_RECORD_PATH: built.releaseRecordPath,
    RH_MISSION_HOST_RUNTIME_CONTRACT_PATH: built.runtimeContractPath,
    RH_MISSION_HOST_MODEL_PROJECTION_PATH: built.projectionPath,
    RH_MISSION_HOST_PYTHON_PATH: built.overrides.pythonPath,
    RH_MISSION_HOST_CODEX_CLI_PATH: built.overrides.codexCliPath,
  }
  const config = readMissionHostConfigFromEnvironment(env, {
    pythonPath: built.overrides.pythonPath,
    codexCliPath: built.overrides.codexCliPath,
  })
  assert.equal(config.missionId, 'mission.rh')
  assert.equal(config.objective, OBJECTIVE)
  assert.equal(config.lockPath, built.overrides.lockPath)
  assert.notEqual(path.dirname(config.lockPath), config.runtimeDir)

  env.RH_MISSION_HOST_RUNTIME_CONTRACT_PATH = path.join(built.root, 'caller-selected-contract.json')
  assert.throws(
    () =>
      readMissionHostConfigFromEnvironment(env, {
        pythonPath: built.overrides.pythonPath,
        codexCliPath: built.overrides.codexCliPath,
      }),
    /differs from the path derived and verified/,
  )
})

test('config rejects runtime semantic drift even when the release record digest matches it', () => {
  const built = fixture()
  const changed = { ...runtimeContract(), extra_semantic_lane: true }
  fs.writeFileSync(built.runtimeContractPath, `${JSON.stringify(changed)}\n`)
  const record = JSON.parse(fs.readFileSync(built.releaseRecordPath, 'utf8')) as Record<string, unknown>
  record.runtime_contract_sha256 = sha256File(built.runtimeContractPath)
  fs.writeFileSync(built.releaseRecordPath, JSON.stringify(record))

  assert.throws(
    () => readMissionHostConfig('mission.rh', built.overrides),
    /closed v1 shape or values/,
  )
})

test('config consumes the exact Python owner model projection emitted during install', () => {
  const built = fixture()
  const python = process.platform === 'win32' ? 'python' : 'python3'
  const source = [
    'import json,sys',
    'from pathlib import Path',
    'root=Path(sys.argv[1]).resolve()',
    'sys.path.insert(0,str(root/"systems"/"mathematical_research"/"packages"/"research_core"))',
    'from research_core.mission_operation_contract import project_model_operations',
    'from research_core.research_model import deep_thaw',
    'print(json.dumps(deep_thaw(project_model_operations()),sort_keys=True,separators=(",",":")))',
  ].join('\n')
  const generated = spawnSync(python, ['-I', '-c', source, REPO_ROOT], { encoding: 'utf8' })
  assert.equal(generated.status, 0, generated.stderr)
  const projection = JSON.parse(generated.stdout) as Record<string, unknown>
  fs.writeFileSync(built.projectionPath, JSON.stringify(projection))
  const record = JSON.parse(fs.readFileSync(built.releaseRecordPath, 'utf8')) as Record<string, unknown>
  record.operation_contract_sha256 = projection.contract_sha256
  record.model_projection_sha256 = sha256File(built.projectionPath)
  fs.writeFileSync(built.releaseRecordPath, JSON.stringify(record))

  const config = readMissionHostConfig('mission.rh', built.overrides)
  assert.equal(config.missionModelProjection.contractSha256, projection.contract_sha256)
  assert.deepEqual(Object.keys(config.missionModelProjection.resultSchemas), [
    'orient',
    'retrieve',
    'record_strategy',
    'record_context',
    'interpret_material',
    'checkpoint',
  ])
  assert.doesNotThrow(() => verifyPinnedRelease(config))
})

test('config rejects the obsolete projection that omits owner result schemas', () => {
  const built = fixture()
  const projection = JSON.parse(fs.readFileSync(built.projectionPath, 'utf8')) as Record<string, unknown>
  delete projection.result_schemas
  fs.writeFileSync(built.projectionPath, JSON.stringify(projection))
  const record = JSON.parse(fs.readFileSync(built.releaseRecordPath, 'utf8')) as Record<string, unknown>
  record.model_projection_sha256 = sha256File(built.projectionPath)
  fs.writeFileSync(built.releaseRecordPath, JSON.stringify(record))

  assert.throws(() => readMissionHostConfig('mission.rh', built.overrides), /wrong closed shape/)
})

test('compatible predecessor verification accepts only an exact immutable semantic/runtime sibling', () => {
  const built = fixture()
  const config = readMissionHostConfig('mission.rh', built.overrides)
  predecessorSibling(built, PREDECESSOR_RELEASE_SHA)
  predecessorSibling(built, HISTORICAL_PREDECESSOR_RELEASE_SHA)

  const verified = verifyCompatiblePredecessorRelease(config, PREDECESSOR_RELEASE_SHA)
  assert.deepEqual(verified, {
    fromReleaseSha: PREDECESSOR_RELEASE_SHA,
    toReleaseSha: RELEASE_SHA,
    compatibilityDigest: verified.compatibilityDigest,
  })
  assert.match(verified.compatibilityDigest, /^[0-9a-f]{64}$/)
  assert.equal(
    verifyCompatiblePredecessorRelease(config, PREDECESSOR_RELEASE_SHA).compatibilityDigest,
    verified.compatibilityDigest,
  )
  const retained = verifyCompatibleReleaseTransition(
    config,
    HISTORICAL_PREDECESSOR_RELEASE_SHA,
    PREDECESSOR_RELEASE_SHA,
  )
  assert.deepEqual(retained, {
    fromReleaseSha: HISTORICAL_PREDECESSOR_RELEASE_SHA,
    toReleaseSha: PREDECESSOR_RELEASE_SHA,
    compatibilityDigest: retained.compatibilityDigest,
  })

  const codexFixture = fixture()
  const codexConfig = readMissionHostConfig('mission.rh', codexFixture.overrides)
  predecessorSibling(codexFixture, PREDECESSOR_RELEASE_SHA, (_root, record) => {
    record.codex_version = '0.143.0'
  })
  assert.throws(
    () => verifyCompatiblePredecessorRelease(codexConfig, PREDECESSOR_RELEASE_SHA),
    /not contract-compatible/,
  )

  const seedFixture = fixture()
  const seedConfig = readMissionHostConfig('mission.rh', seedFixture.overrides)
  predecessorSibling(seedFixture, PREDECESSOR_RELEASE_SHA, (root) => {
    fs.appendFileSync(
      path.join(
        root,
        'systems',
        'mathematical_research',
        'contracts',
        'rh_autonomous_mission_seed.v1.json',
      ),
      '{}\n',
    )
  })
  assert.throws(
    () => verifyCompatiblePredecessorRelease(seedConfig, PREDECESSOR_RELEASE_SHA),
    /Mission seed differs from its root-owned release record/,
  )

  const policyFixture = fixture()
  const policyConfig = readMissionHostConfig('mission.rh', policyFixture.overrides)
  predecessorSibling(policyFixture, PREDECESSOR_RELEASE_SHA, (root) => {
    const policyPath = path.join(
      root,
      'systems',
      'mathematical_research',
      'contracts',
      'rh_cognitive_execution_policy.v1.json',
    )
    const policy = JSON.parse(fs.readFileSync(policyPath, 'utf8')) as Record<string, unknown>
    policy.model = 'gpt-5.5'
    fs.writeFileSync(policyPath, JSON.stringify(policy))
  })
  assert.throws(
    () => verifyCompatiblePredecessorRelease(policyConfig, PREDECESSOR_RELEASE_SHA),
    /cognitive execution policy differs/,
  )

  assert.throws(() => verifyCompatiblePredecessorRelease(config, RELEASE_SHA), /supported immutable recovery edge/)
  assert.throws(() => verifyCompatiblePredecessorRelease(config, 'not-a-sha'), /supported immutable recovery edge/)
  assert.throws(
    () => verifyCompatiblePredecessorRelease(config, HISTORICAL_PREDECESSOR_RELEASE_SHA),
    /not one supported immutable recovery edge/,
  )
  const missingFixture = fixture()
  const missingConfig = readMissionHostConfig('mission.rh', missingFixture.overrides)
  assert.throws(
    () => verifyCompatiblePredecessorRelease(missingConfig, PREDECESSOR_RELEASE_SHA),
    /compatible release root does not exist/,
  )
})

test('JSON state store accepts only the exact attributable c11 predecessor lineage', async () => {
  const built = fixture()
  const config = readMissionHostConfig('mission.rh', built.overrides)
  predecessorSibling(built, PREDECESSOR_RELEASE_SHA)
  predecessorSibling(built, HISTORICAL_PREDECESSOR_RELEASE_SHA)
  const retained = verifyCompatibleReleaseTransition(
    config,
    HISTORICAL_PREDECESSOR_RELEASE_SHA,
    PREDECESSOR_RELEASE_SHA,
  )
  fs.mkdirSync(path.dirname(config.statePath), { recursive: true })
  const v2 = {
    schemaVersion: HOST_STATE_SCHEMA_VERSION,
    releaseSha: PREDECESSOR_RELEASE_SHA,
    projectId: config.projectId,
    missionId: config.missionId,
    qualificationId: qualificationIdForRelease(config.missionId, HISTORICAL_PREDECESSOR_RELEASE_SHA),
    activeEpoch: null,
    continuity: {
      kind: 'failed_epoch',
      handle: 'failed:thread.c11-successor',
      disposition: null,
      epochThreadId: 'thread.c11-successor',
    },
    completedEpochReceipts: [],
    releaseTransitions: [
      {
        fromReleaseSha: HISTORICAL_PREDECESSOR_RELEASE_SHA,
        toReleaseSha: PREDECESSOR_RELEASE_SHA,
        sourceActiveEpochThreadId: 'thread.d51',
        reconciledContinuity: { kind: 'failed_epoch', handle: 'failed:thread.d51' },
        compatibilityDigest: retained.compatibilityDigest,
        transitionedAt: '2026-08-19T00:00:00Z',
      },
    ],
    updatedAt: '2026-08-19T00:00:00Z',
  }
  fs.writeFileSync(config.statePath, JSON.stringify(v2))
  const loaded = await new JsonMissionHostStateStore(config).load()
  assert.equal(loaded.schemaVersion, HOST_STATE_SCHEMA_VERSION)
  assert.equal(loaded.releaseSha, PREDECESSOR_RELEASE_SHA)

  const directActive = {
    role: 'fresh_successor',
    phase: 'registered',
    threadId: 'thread.c11-successor',
    rootTurnId: 'turn.c11-successor',
    sessionId: 'thread.c11-successor',
    appServerPid: 1001,
    objective: `${config.objective}\nFresh-successor duty: reconstruct the durable frontier and independently adopt, revise, or stop.`,
    tokenBudget: config.tokenBudget,
    wallClockMs: config.wallClockMs,
    maxConcurrentSubagents: config.maxConcurrentSubagents,
    workspaceRoot: path.join(config.goalsRoot, 'epoch-c11-successor'),
    predecessorCheckpointHandle: 'failed:thread.d51',
    openingDisposition: 'adopt',
    executiveEpochHandle: `ctxh1/evidence/epoch.thread.c11-successor/1/${'e'.repeat(64)}`,
    executiveEpochId: 'epoch.thread.c11-successor',
    operational: {
      nativeChildren: [],
      strategyHandle: null,
      strategyEventOrdinal: null,
      checkpointIntent: null,
      checkpointHandle: null,
      checkpointDisposition: null,
      checkpointEventOrdinal: null,
    },
  }
  const activeV2 = {
    ...v2,
    activeEpoch: directActive,
    continuity: {
      kind: 'failed_epoch',
      handle: 'failed:thread.d51',
      disposition: null,
      epochThreadId: 'thread.d51',
    },
  }
  fs.writeFileSync(config.statePath, JSON.stringify(activeV2))
  await new JsonMissionHostStateStore(config).load()
  fs.writeFileSync(
    config.statePath,
    JSON.stringify({
      ...activeV2,
      activeEpoch: {
        ...directActive,
        role: 'predecessor',
        objective: config.objective,
        predecessorCheckpointHandle: null,
        openingDisposition: 'initial',
      },
    }),
  )
  await assert.rejects(
    () => new JsonMissionHostStateStore(config).load(),
    /not the direct recovery successor/,
  )
  fs.writeFileSync(
    config.statePath,
    JSON.stringify({
      ...activeV2,
      activeEpoch: { ...directActive, predecessorCheckpointHandle: 'failed:wrong' },
    }),
  )
  await assert.rejects(
    () => new JsonMissionHostStateStore(config).load(),
    /not the direct recovery successor/,
  )

  fs.writeFileSync(
    config.statePath,
    JSON.stringify({ ...v2, qualificationId: 'qualification.rh-mission.unrelated' }),
  )
  await assert.rejects(
    () => new JsonMissionHostStateStore(config).load(),
    /preserved release lineage/,
  )

  fs.writeFileSync(
    config.statePath,
    JSON.stringify({
      ...v2,
      releaseSha: RELEASE_SHA,
      qualificationId: config.qualificationId,
    }),
  )
  await assert.rejects(
    () => new JsonMissionHostStateStore(config).load(),
    /preserved release lineage/,
  )

  for (const invalidTransitions of [
    [{ ...v2.releaseTransitions[0], compatibilityDigest: '0'.repeat(64) }],
    [
      { ...v2.releaseTransitions[0], fromReleaseSha: PREDECESSOR_RELEASE_SHA },
    ],
    [...v2.releaseTransitions, v2.releaseTransitions[0], v2.releaseTransitions[0]],
  ]) {
    fs.writeFileSync(
      config.statePath,
      JSON.stringify({ ...v2, releaseTransitions: invalidTransitions }),
    )
    await assert.rejects(() => new JsonMissionHostStateStore(config).load())
  }

  const latest = verifyCompatiblePredecessorRelease(config, PREDECESSOR_RELEASE_SHA)
  const twoEdge = {
    ...v2,
    releaseSha: RELEASE_SHA,
    continuity: {
      kind: 'failed_epoch',
      handle: 'failed:thread.c11-successor',
      disposition: null,
      epochThreadId: 'thread.c11-successor',
    },
    releaseTransitions: [
      v2.releaseTransitions[0],
      {
        fromReleaseSha: PREDECESSOR_RELEASE_SHA,
        toReleaseSha: RELEASE_SHA,
        sourceActiveEpochThreadId: 'thread.c11-successor',
        reconciledContinuity: {
          kind: 'failed_epoch',
          handle: 'failed:thread.c11-successor',
        },
        compatibilityDigest: latest.compatibilityDigest,
        transitionedAt: '2026-08-19T01:00:00Z',
      },
    ],
  }
  fs.writeFileSync(config.statePath, JSON.stringify(twoEdge))
  await new JsonMissionHostStateStore(config).load()
  for (const invalidTransitions of [
    [...twoEdge.releaseTransitions].reverse(),
    [
      twoEdge.releaseTransitions[0],
      { ...twoEdge.releaseTransitions[1], compatibilityDigest: '0'.repeat(64) },
    ],
    [...twoEdge.releaseTransitions, twoEdge.releaseTransitions[1]],
  ]) {
    fs.writeFileSync(
      config.statePath,
      JSON.stringify({ ...twoEdge, releaseTransitions: invalidTransitions }),
    )
    await assert.rejects(() => new JsonMissionHostStateStore(config).load())
  }

  const wrongReceipt = {
    role: 'fresh_successor',
    threadId: 'thread.replacement',
    rootTurnId: 'turn.replacement',
    sessionId: 'thread.replacement',
    appServerPid: 1002,
    openingDisposition: 'stop',
    predecessorCheckpointHandle: 'failed:wrong',
    executiveEpochHandle: 'executive:thread.replacement',
    workspaceRoot: path.join(config.goalsRoot, 'epoch-replacement'),
    workspaceRealPath: path.join(config.goalsRoot, 'epoch-replacement'),
    goalsRootRealPath: config.goalsRoot,
    modelAttestation: {
      rootThreadId: 'thread.replacement',
      cognitivePolicyId: config.cognitivePolicyId,
      policyCanonicalSha256: config.policyCanonicalSha256,
    },
    nativeDelegationCount: 0,
    nativeMaterialObservationCount: 0,
    nativeChildren: [],
    strategyHandle: null,
    strategyEventOrdinal: null,
    checkpointHandle: null,
    checkpointEventOrdinal: null,
    ownerContinuityHandle: 'executive:thread.replacement',
    disposition: 'stop',
  }
  fs.writeFileSync(
    config.statePath,
    JSON.stringify({
      ...twoEdge,
      continuity: {
        kind: 'executive_epoch',
        handle: wrongReceipt.ownerContinuityHandle,
        disposition: 'stop',
        epochThreadId: wrongReceipt.threadId,
      },
      completedEpochReceipts: [wrongReceipt],
    }),
  )
  await assert.rejects(
    () => new JsonMissionHostStateStore(config).load(),
    /not the one replacement/,
  )
})

test('runtime lock rejects a second live owner and releases by token', async () => {
  const runtimeDir = fs.mkdtempSync(path.join(os.tmpdir(), 'rh-mission-lock-'))
  const lockPath = path.join(runtimeDir, 'mission-host.lock.json')
  const lock = await acquireRuntimeLock(lockPath, RELEASE_SHA)
  await assert.rejects(() => acquireRuntimeLock(lockPath, RELEASE_SHA), /another RH Mission Host process/)
  await lock.release()
  assert.equal(fs.existsSync(lockPath), false)
})

import assert from 'node:assert/strict'
import { createHash } from 'node:crypto'
import fs from 'node:fs'
import os from 'node:os'
import path from 'node:path'
import test from 'node:test'
import { fileURLToPath } from 'node:url'

import {
  PINNED_CODEX_CLI_VERSION,
  PINNED_MODEL_CATALOG_RELATIVE_PATH,
  acquireRuntimeLock,
  readMissionHostConfig,
  readMissionHostConfigFromEnvironment,
  type MissionHostPathOverrides,
} from './config.js'

const RELEASE_SHA = 'a'.repeat(40)
const PINNED_MODEL_CATALOG_SOURCE = path.resolve(
  path.dirname(fileURLToPath(import.meta.url)),
  '..',
  'assets',
  `codex-model-catalog.${PINNED_CODEX_CLI_VERSION}.json`,
)
const PINNED_MODEL_CATALOG_SHA256 = '4fa809978297faa3e26acdf4fcdac44d711bf02da978ceef66cd503cf7064248'
const OBJECTIVE =
  'Advance the current Riemann Hypothesis frontier by selecting the highest-value credible work, using workers adaptively when useful, preserving and interpreting valuable material, updating Strategy, and committing a truthful checkpoint.'
function runtimeContract(): Record<string, unknown> {
  return {
    schema_version: 'mathematical_research.rh_autonomous_mission_runtime.v1',
    project_id: 'project.riemann_hypothesis',
    objective: OBJECTIVE,
    runtime_settings: {
      poll_interval_ms: 2000,
    },
  }
}

function modelProjection(): Record<string, unknown> {
  const inputSchema = {
    type: 'object',
    properties: {
      operation: {
        type: 'string',
        enum: [
          'orient',
          'retrieve',
          'record_context',
          'interpret_material',
          'record_candidate',
          'record_branch',
          'synthesize',
          'record_strategy',
          'checkpoint',
        ],
      },
      input: { type: 'object' },
    },
    required: ['operation', 'input'],
    additionalProperties: false,
  }
  return {
    schema_version: 'mathematical_research.mission_model_projection.v1',
    allowed_operations: [
      'orient',
      'retrieve',
      'record_context',
      'interpret_material',
      'record_candidate',
      'record_branch',
      'synthesize',
      'record_strategy',
      'checkpoint',
    ],
    input_schema: inputSchema,
  }
}

type Fixture = {
  root: string
  repoRoot: string
  overrides: MissionHostPathOverrides
  runtimeContractPath: string
  projectionPath: string
  modelCatalogPath: string
}

function fixture(): Fixture {
  const root = fs.mkdtempSync(path.join(os.tmpdir(), 'rh-mission-config-'))
  const repoRoot = path.join(root, RELEASE_SHA)
  const workspaceRoot = path.join(root, 'projects', 'mission.rh')
  const goalsRoot = path.join(root, 'goals')
  const runtimeDir = path.join(root, 'runtime', 'mission.rh')
  const codexHome = path.join(root, 'codex-home')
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
  const projectionPath = path.join(repoRoot, '.vector-mosaic-rh-mission-model-projection.json')
  const modelCatalogPath = path.join(repoRoot, ...PINNED_MODEL_CATALOG_RELATIVE_PATH.split('/'))
  const pythonPath = path.join(root, 'python3')
  const codexCliPath = path.join(root, 'codex')
  for (const filePath of [
    missionScriptPath,
    entrypointPath,
    runtimeContractPath,
    missionSeedPath,
    projectionPath,
    modelCatalogPath,
    pythonPath,
    codexCliPath,
  ]) {
    fs.mkdirSync(path.dirname(filePath), { recursive: true })
  }
  fs.mkdirSync(workspaceRoot, { recursive: true })
  fs.mkdirSync(codexHome, { recursive: true })
  fs.writeFileSync(missionScriptPath, '# owner bridge\n')
  fs.writeFileSync(entrypointPath, '// built host\n')
  fs.writeFileSync(runtimeContractPath, `${JSON.stringify(runtimeContract())}\n`)
  fs.writeFileSync(missionSeedPath, '{}\n')
  fs.writeFileSync(projectionPath, `${JSON.stringify(modelProjection())}\n`)
  fs.writeFileSync(modelCatalogPath, fs.readFileSync(PINNED_MODEL_CATALOG_SOURCE))
  fs.writeFileSync(pythonPath, '')
  fs.writeFileSync(codexCliPath, '')
  return {
    root,
    repoRoot,
    runtimeContractPath,
    projectionPath,
    modelCatalogPath,
    overrides: {
      repoRoot,
      missionWorkspaceRoot: workspaceRoot,
      goalsRoot,
      runtimeDir,
      codexHome,
      lockPath,
      pythonPath,
      codexCliPath,
    },
  }
}

test('config consumes the lean operational contract without a release proof graph', () => {
  const built = fixture()
  const config = readMissionHostConfig('mission.rh', built.overrides)

  assert.equal(config.releaseSha, RELEASE_SHA)
  assert.equal(config.objective, OBJECTIVE)
  assert.equal('bridgeTimeoutMs' in config, false)
  assert.equal('wallClockMs' in config, false)
  assert.equal('maxConcurrentSubagents' in config, false)
  assert.equal(config.expectedCliVersion, '0.144.1')
  assert.equal(config.expectedModelProvider, 'openai')
  assert.equal(config.expectedModel, 'gpt-5.6-sol')
  assert.equal(config.reasoningEffort, 'ultra')
  assert.equal(config.modelCatalogPath, built.modelCatalogPath)
  assert.equal(config.codexHome, built.overrides.codexHome)
  assert.equal(config.missionModelProjection.inputSchema.type, 'object')
})

test('pinned model catalog is the complete Codex 0.144.1 Sol record narrowed only to Ultra', () => {
  const bytes = fs.readFileSync(PINNED_MODEL_CATALOG_SOURCE)
  assert.equal(PINNED_CODEX_CLI_VERSION, '0.144.1')
  assert.equal(createHash('sha256').update(bytes).digest('hex'), PINNED_MODEL_CATALOG_SHA256)
  const catalog = JSON.parse(bytes.toString('utf8')) as {
    models: Array<Record<string, unknown>>
  }
  assert.deepEqual(Object.keys(catalog), ['models'])
  assert.equal(catalog.models.length, 1)
  const model = catalog.models[0]!
  assert.equal(Object.keys(model).length, 35)
  assert.equal(model.slug, 'gpt-5.6-sol')
  assert.equal(model.default_reasoning_level, 'ultra')
  assert.deepEqual(model.supported_reasoning_levels, [
    { effort: 'ultra', description: 'Maximum reasoning with automatic task delegation' },
  ])
  assert.equal(typeof model.base_instructions, 'string')
  assert.equal(typeof model.model_messages, 'object')
  assert.equal(typeof model.truncation_policy, 'object')
})

test('production launch derives internal contract paths from the immutable release root', () => {
  const built = fixture()
  const env: NodeJS.ProcessEnv = {
    RH_MISSION_HOST_MISSION_ID: 'mission.rh',
    RH_MISSION_HOST_RELEASE_COMMIT: RELEASE_SHA,
    RH_MISSION_HOST_REPO_ROOT: built.repoRoot,
    RH_MISSION_HOST_WORKSPACE_ROOT: built.overrides.missionWorkspaceRoot,
    RH_MISSION_HOST_RUNTIME_DIR: built.overrides.runtimeDir,
    CODEX_HOME: built.overrides.codexHome,
    RH_MISSION_RUNTIME_LOCK: built.overrides.lockPath,
    RH_MISSION_HOST_PYTHON_PATH: built.overrides.pythonPath,
    RH_MISSION_HOST_CODEX_CLI_PATH: built.overrides.codexCliPath,
  }
  const config = readMissionHostConfigFromEnvironment(env, {
    pythonPath: built.overrides.pythonPath,
    codexCliPath: built.overrides.codexCliPath,
    codexHome: built.overrides.codexHome,
  })
  assert.equal(config.missionId, 'mission.rh')
  assert.equal(config.releaseSha, RELEASE_SHA)
  assert.equal(config.codexHome, built.overrides.codexHome)
})

test('production launch rejects a CODEX_HOME outside the configured protected root', () => {
  const built = fixture()
  const env: NodeJS.ProcessEnv = {
    RH_MISSION_HOST_MISSION_ID: 'mission.rh',
    RH_MISSION_HOST_RELEASE_COMMIT: RELEASE_SHA,
    RH_MISSION_HOST_REPO_ROOT: built.repoRoot,
    RH_MISSION_HOST_WORKSPACE_ROOT: built.overrides.missionWorkspaceRoot,
    RH_MISSION_HOST_RUNTIME_DIR: built.overrides.runtimeDir,
    RH_MISSION_RUNTIME_LOCK: built.overrides.lockPath,
    RH_MISSION_HOST_PYTHON_PATH: built.overrides.pythonPath,
    RH_MISSION_HOST_CODEX_CLI_PATH: built.overrides.codexCliPath,
    CODEX_HOME: path.join(built.root, 'different-codex-home'),
  }
  assert.throws(
    () =>
      readMissionHostConfigFromEnvironment(env, {
        pythonPath: built.overrides.pythonPath,
        codexCliPath: built.overrides.codexCliPath,
        codexHome: built.overrides.codexHome,
      }),
    /CODEX_HOME differs from the path derived and verified/,
  )
})

test('config rejects a Codex home that overlaps a Goal-readable or writable root', () => {
  const built = fixture()
  assert.throws(
    () =>
      readMissionHostConfig('mission.rh', {
        ...built.overrides,
        codexHome: built.overrides.repoRoot,
      }),
    /paths must not overlap/,
  )
})

test('config rejects model-catalog policy drift before starting Codex', () => {
  const built = fixture()
  const catalog = JSON.parse(fs.readFileSync(built.modelCatalogPath, 'utf8')) as {
    models: Array<Record<string, unknown>>
  }
  catalog.models[0]!.default_reasoning_level = 'low'
  fs.writeFileSync(built.modelCatalogPath, JSON.stringify(catalog))
  assert.throws(
    () => readMissionHostConfig('mission.rh', built.overrides),
    /exact Sol\/Ultra policy/,
  )
})

test('config rejects removed quota fields plus prior role choreography', () => {
  const built = fixture()
  const old = runtimeContract()
  old.runtime_settings = {
    token_budget: 200000,
    wall_clock_ms: 21600000,
    max_concurrent_subagents: 2,
    max_epochs_per_run: 2,
    poll_interval_ms: 2000,
  }
  old.delegation = {
    required_native_roles: ['constructive', 'hostile'],
    required_count: 2,
    capture_assignment_and_output_before_completion: true,
  }
  fs.writeFileSync(built.runtimeContractPath, JSON.stringify(old))
  assert.throws(() => readMissionHostConfig('mission.rh', built.overrides), /wrong closed shape/)
})

test('config validates model-facing owner structure directly', () => {
  const built = fixture()
  const projection = modelProjection()
  delete projection.input_schema
  fs.writeFileSync(built.projectionPath, JSON.stringify(projection))
  assert.throws(() => readMissionHostConfig('mission.rh', built.overrides), /pinned owner contract/)
})

test('config rejects the obsolete six-operation model projection', () => {
  const built = fixture()
  const projection = modelProjection()
  projection.allowed_operations = [
    'orient',
    'retrieve',
    'record_strategy',
    'record_context',
    'interpret_material',
    'checkpoint',
  ]
  fs.writeFileSync(built.projectionPath, JSON.stringify(projection))
  assert.throws(() => readMissionHostConfig('mission.rh', built.overrides), /pinned owner contract/)
})

test('runtime lock rejects a second live owner and releases by token', async () => {
  const runtimeDir = fs.mkdtempSync(path.join(os.tmpdir(), 'rh-mission-lock-'))
  const lockPath = path.join(runtimeDir, 'mission-host.lock.json')
  const lock = await acquireRuntimeLock(lockPath, RELEASE_SHA)
  await assert.rejects(() => acquireRuntimeLock(lockPath, RELEASE_SHA), /another RH Mission Host process/)
  await lock.release()
  assert.equal(fs.existsSync(lockPath), false)
})

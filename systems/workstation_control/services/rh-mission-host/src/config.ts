import { createHash, randomUUID } from 'node:crypto'
import fs from 'node:fs'
import path from 'node:path'
import { fileURLToPath } from 'node:url'

export const PINNED_MODEL_PROVIDER = 'openai' as const
export const PINNED_MODEL = 'gpt-5.6-sol' as const
export const PINNED_REASONING_EFFORT = 'ultra' as const
export const PINNED_CODEX_VERSION = '0.144.1' as const
export const PINNED_COGNITIVE_POLICY_ID = 'rh.cognitive_execution.openai.gpt-5.6-sol.ultra.v1'
export const PINNED_COGNITIVE_POLICY_SHA256 =
  'a61babe65d78a4bd136c6e446756cd00e8bc7d029b6cb4928a8e4901ff88898e'
export const PROVISIONAL_V1_PREDECESSOR_RELEASE_SHA = '0000000000000000000000000000000000000000'
export const PROVISIONAL_V2_PREDECESSOR_RELEASE_SHA = '0000000000000000000000000000000000000000'
export const PROVISIONAL_V3_PREDECESSOR_RELEASE_SHA = '0000000000000000000000000000000000000000'

const MODEL_PROJECTION_SCHEMA_VERSION = 'mathematical_research.mission_model_projection.v1'
const OPERATION_CONTRACT_SCHEMA_VERSION = 'mathematical_research.mission_operation_contract.v1'
const RUNTIME_CONTRACT_SCHEMA_VERSION = 'mathematical_research.rh_autonomous_mission_runtime.v1'
const RELEASE_RECORD_SCHEMA_VERSION = 'wc.rh_mission_host_release.v1'
const RELEASE_RECORD_NAME = '.vector-mosaic-rh-mission-release.json'
const MODEL_PROJECTION_NAME = '.vector-mosaic-rh-mission-model-projection.json'
const RUNTIME_CONTRACT_RELATIVE_PATH =
  'systems/mathematical_research/contracts/rh_autonomous_mission_runtime.v1.json'
const COGNITIVE_POLICY_RELATIVE_PATH =
  'systems/mathematical_research/contracts/rh_cognitive_execution_policy.v1.json'
const MISSION_SEED_RELATIVE_PATH =
  'systems/mathematical_research/contracts/rh_autonomous_mission_seed.v1.json'
const SERVICE_ENTRYPOINT_RELATIVE_PATH =
  'systems/workstation_control/services/rh-mission-host/dist/main.js'
const REQUIRED_OPERATIONS = [
  'orient',
  'retrieve',
  'record_strategy',
  'record_context',
  'interpret_material',
  'checkpoint',
] as const
const SHA256 = /^[0-9a-f]{64}$/
const RELEASE_SHA = /^[0-9a-f]{40}$/
const MISSION_ID = /^[A-Za-z0-9][A-Za-z0-9._:-]{0,127}$/
const DEFAULT_WORKSPACE_ROOT = '/example/research-state/rh-mission/projects'
const DEFAULT_GOALS_ROOT = '/example/research-state/rh-mission/goals'
const DEFAULT_RUNTIME_ROOT = '/example/research-state/rh-mission/runtime'
const DEFAULT_RUNTIME_LOCK_PATH = '/example/run-rh-mission/runtime.lock'
const DEFAULT_PYTHON_PATH = '/usr/bin/python3'
const DEFAULT_CODEX_CLI_PATH = '/usr/bin/codex'
const DEFAULT_REPO_ROOT = path.resolve(
  path.dirname(fileURLToPath(import.meta.url)),
  '..',
  '..',
  '..',
  '..',
  '..',
)

const EXPECTED_RUNTIME_CONTRACT = {
  schema_version: RUNTIME_CONTRACT_SCHEMA_VERSION,
  profile_id: 'rh.autonomous_mission.runtime.remote-host.v1',
  project_id: 'project.riemann_hypothesis',
  objective:
    'Advance the current Riemann Hypothesis frontier by selecting the highest-value mathematically credible route, obtaining exactly one constructive and one hostile independent native analysis, preserving and interpreting both, synthesizing the resulting Strategy, and committing a truthful Continuation Checkpoint.',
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
  mission_tools: REQUIRED_OPERATIONS,
  disabled_mcp_server_names: [],
  synthetic_disabled_mcp_server_names: [],
  cognitive_policy_ref: 'systems/mathematical_research/contracts/rh_cognitive_execution_policy.v1.json',
  effects: {
    mission_state: 'noncanonical',
    canonical_rh: 'none',
    public: 'none',
  },
} as const

export interface MissionModelProjection {
  schemaVersion: typeof MODEL_PROJECTION_SCHEMA_VERSION
  contractSchemaVersion: typeof OPERATION_CONTRACT_SCHEMA_VERSION
  contractSha256: string
  inputSchemaSha256: string
  allowedOperations: readonly string[]
  inputSchema: Record<string, unknown>
  resultSchemas: Readonly<Record<string, Record<string, unknown>>>
}

export interface MissionReleaseRecord {
  schemaVersion: typeof RELEASE_RECORD_SCHEMA_VERSION
  releaseSha: string
  bundleSha256: string
  bundleSize: number
  nodeVersion: string
  pnpmVersion: string
  codexVersion: string
  servicePackage: '@workstation-control/rh-mission-host'
  entrypointSha256: string
  modelProjectionPath: typeof MODEL_PROJECTION_NAME
  modelProjectionSha256: string
  missionSeedPath: typeof MISSION_SEED_RELATIVE_PATH
  missionSeedSha256: string
  operationContractSha256: string
  runtimeContractPath: typeof RUNTIME_CONTRACT_RELATIVE_PATH
  runtimeContractSha256: string
}

export interface MissionHostConfig {
  repoRoot: string
  releaseSha: string
  releaseRecordPath: string
  releaseRecord: MissionReleaseRecord
  serviceEntrypointPath: string
  runtimeContractPath: string
  runtimeContractSha256: string
  cognitivePolicyPath: string
  missionWorkspaceRoot: string
  goalsRoot: string
  runtimeDir: string
  statePath: string
  lockPath: string
  pythonPath: string
  codexCliPath: string
  missionScriptPath: string
  missionModelProjectionPath: string
  missionModelProjection: MissionModelProjection
  projectId: string
  missionId: string
  qualificationId: string
  objective: string
  tokenBudget: number
  wallClockMs: number
  maxConcurrentSubagents: number
  maxCompletedEpochs: number
  pollIntervalMs: number
  bridgeTimeoutMs: number
  permissionProfileId: string
  disabledMcpServerNames: readonly string[]
  syntheticDisabledMcpServerNames: readonly string[]
  expectedModelProvider: typeof PINNED_MODEL_PROVIDER
  expectedModel: typeof PINNED_MODEL
  reasoningEffort: typeof PINNED_REASONING_EFFORT
  cognitivePolicyId: typeof PINNED_COGNITIVE_POLICY_ID
  policyCanonicalSha256: typeof PINNED_COGNITIVE_POLICY_SHA256
}

export interface CompatiblePredecessorRelease {
  fromReleaseSha: string
  toReleaseSha: string
  compatibilityDigest: string
}

/** Path injection exists for focused tests; production obtains only mission_id from its launcher. */
export interface MissionHostPathOverrides {
  repoRoot?: string
  missionWorkspaceRoot?: string
  goalsRoot?: string
  runtimeDir?: string
  lockPath?: string
  pythonPath?: string
  codexCliPath?: string
}

export interface RuntimeLock {
  readonly path: string
  release(): Promise<void>
}

function isRecord(value: unknown): value is Record<string, unknown> {
  return typeof value === 'object' && value !== null && !Array.isArray(value)
}

function canonicalJson(value: unknown): string {
  if (value === null || typeof value === 'boolean' || typeof value === 'string') {
    return JSON.stringify(value)
  }
  if (typeof value === 'number' && Number.isFinite(value)) {
    return JSON.stringify(value)
  }
  if (Array.isArray(value)) {
    return `[${value.map(canonicalJson).join(',')}]`
  }
  if (isRecord(value)) {
    return `{${Object.keys(value)
      .sort()
      .map((key) => `${JSON.stringify(key)}:${canonicalJson(value[key])}`)
      .join(',')}}`
  }
  throw new Error('owner JSON contains a non-JSON value')
}

export function sha256CanonicalJson(value: unknown): string {
  return createHash('sha256').update(canonicalJson(value), 'utf8').digest('hex')
}

function fileSha256(pathValue: string): string {
  return createHash('sha256').update(fs.readFileSync(pathValue)).digest('hex')
}

function requiredText(value: unknown, label: string): string {
  if (typeof value !== 'string' || !value || value.trim() !== value) {
    throw new Error(`${label} must be one non-empty trimmed string`)
  }
  return value
}

function requireExactKeys(value: Record<string, unknown>, expected: readonly string[], label: string): void {
  const actual = Object.keys(value).sort()
  const sortedExpected = [...expected].sort()
  if (actual.length !== sortedExpected.length || actual.some((key, index) => key !== sortedExpected[index])) {
    throw new Error(`${label} has the wrong closed shape`)
  }
}

function requireExisting(pathValue: string, kind: 'file' | 'directory', label: string): void {
  let stat: fs.Stats
  try {
    stat = fs.statSync(pathValue)
  } catch (error) {
    throw new Error(`${label} does not exist: ${pathValue}`, { cause: error })
  }
  if ((kind === 'file' && !stat.isFile()) || (kind === 'directory' && !stat.isDirectory())) {
    throw new Error(`${label} is not a ${kind}: ${pathValue}`)
  }
}

function requireRootOwnedImmutablePath(pathValue: string, kind: 'file' | 'directory', label: string): fs.Stats {
  let stat: fs.Stats
  try {
    stat = fs.lstatSync(pathValue)
  } catch (error) {
    throw new Error(`${label} does not exist: ${pathValue}`, { cause: error })
  }
  if (stat.isSymbolicLink()) {
    throw new Error(`${label} must not be a symbolic link`)
  }
  if ((kind === 'file' && !stat.isFile()) || (kind === 'directory' && !stat.isDirectory())) {
    throw new Error(`${label} is not a ${kind}: ${pathValue}`)
  }
  if (process.platform !== 'win32' && (stat.uid !== 0 || (stat.mode & 0o022) !== 0)) {
    throw new Error(`${label} must be root-owned and not group/world writable`)
  }
  return stat
}

function requireAbsolutePath(value: string, label: string): string {
  if (!path.isAbsolute(value)) {
    throw new Error(`${label} must be an absolute path`)
  }
  return path.resolve(value)
}

function pathKey(value: string): string {
  const resolved = path.resolve(value)
  return process.platform === 'win32' ? resolved.toLowerCase() : resolved
}

function pathsOverlap(left: string, right: string): boolean {
  const leftKey = pathKey(left)
  const rightKey = pathKey(right)
  const relativeLeft = path.relative(leftKey, rightKey)
  const relativeRight = path.relative(rightKey, leftKey)
  return (
    leftKey === rightKey ||
    (!relativeLeft.startsWith('..') && !path.isAbsolute(relativeLeft)) ||
    (!relativeRight.startsWith('..') && !path.isAbsolute(relativeRight))
  )
}

function readJsonFile(filePath: string, label: string): unknown {
  try {
    return JSON.parse(fs.readFileSync(filePath, 'utf8'))
  } catch (error) {
    throw new Error(`${label} is not one readable JSON document`, { cause: error })
  }
}

function loadReleaseRecord(recordPath: string): MissionReleaseRecord {
  requireRootOwnedImmutablePath(recordPath, 'file', 'RH Mission release record')
  const value = readJsonFile(recordPath, 'RH Mission release record')
  if (!isRecord(value)) {
    throw new Error('RH Mission release record must be one object')
  }
  requireExactKeys(
    value,
    [
      'schema_version',
      'release_sha',
      'bundle_sha256',
      'bundle_size',
      'node_version',
      'pnpm_version',
      'codex_version',
      'service_package',
      'entrypoint_sha256',
      'model_projection_path',
      'model_projection_sha256',
      'mission_seed_path',
      'mission_seed_sha256',
      'operation_contract_sha256',
      'runtime_contract_path',
      'runtime_contract_sha256',
    ],
    'RH Mission release record',
  )
  const releaseSha = requiredText(value.release_sha, 'release record release_sha')
  const bundleSha256 = requiredText(value.bundle_sha256, 'release record bundle_sha256')
  const entrypointSha256 = requiredText(value.entrypoint_sha256, 'release record entrypoint_sha256')
  const modelProjectionSha256 = requiredText(
    value.model_projection_sha256,
    'release record model_projection_sha256',
  )
  const operationContractSha256 = requiredText(
    value.operation_contract_sha256,
    'release record operation_contract_sha256',
  )
  const missionSeedSha256 = requiredText(value.mission_seed_sha256, 'release record mission_seed_sha256')
  const runtimeContractSha256 = requiredText(
    value.runtime_contract_sha256,
    'release record runtime_contract_sha256',
  )
  if (
    value.schema_version !== RELEASE_RECORD_SCHEMA_VERSION ||
    !RELEASE_SHA.test(releaseSha) ||
    !SHA256.test(bundleSha256) ||
    !Number.isSafeInteger(value.bundle_size) ||
    (value.bundle_size as number) <= 0 ||
    value.service_package !== '@workstation-control/rh-mission-host' ||
    !SHA256.test(entrypointSha256) ||
    value.model_projection_path !== MODEL_PROJECTION_NAME ||
    !SHA256.test(modelProjectionSha256) ||
    value.mission_seed_path !== MISSION_SEED_RELATIVE_PATH ||
    !SHA256.test(missionSeedSha256) ||
    !SHA256.test(operationContractSha256) ||
    value.runtime_contract_path !== RUNTIME_CONTRACT_RELATIVE_PATH ||
    !SHA256.test(runtimeContractSha256)
  ) {
    throw new Error('RH Mission release record differs from the closed release contract')
  }
  return {
    schemaVersion: RELEASE_RECORD_SCHEMA_VERSION,
    releaseSha,
    bundleSha256,
    bundleSize: value.bundle_size as number,
    nodeVersion: requiredText(value.node_version, 'release record node_version'),
    pnpmVersion: requiredText(value.pnpm_version, 'release record pnpm_version'),
    codexVersion: requiredText(value.codex_version, 'release record codex_version'),
    servicePackage: '@workstation-control/rh-mission-host',
    entrypointSha256,
    modelProjectionPath: MODEL_PROJECTION_NAME,
    modelProjectionSha256,
    missionSeedPath: MISSION_SEED_RELATIVE_PATH,
    missionSeedSha256,
    operationContractSha256,
    runtimeContractPath: RUNTIME_CONTRACT_RELATIVE_PATH,
    runtimeContractSha256,
  }
}

function loadRuntimeContract(contractPath: string, expectedSha256: string): typeof EXPECTED_RUNTIME_CONTRACT {
  requireRootOwnedImmutablePath(contractPath, 'file', 'RH autonomous Mission runtime contract')
  if (fileSha256(contractPath) !== expectedSha256) {
    throw new Error('RH autonomous Mission runtime contract digest differs from the release record')
  }
  const value = readJsonFile(contractPath, 'RH autonomous Mission runtime contract')
  if (canonicalJson(value) !== canonicalJson(EXPECTED_RUNTIME_CONTRACT)) {
    throw new Error('RH autonomous Mission runtime contract differs from the closed v1 shape or values')
  }
  return value as typeof EXPECTED_RUNTIME_CONTRACT
}

function loadCognitivePolicy(policyPath: string): unknown {
  requireRootOwnedImmutablePath(policyPath, 'file', 'RH cognitive execution policy')
  const value = readJsonFile(policyPath, 'RH cognitive execution policy')
  if (
    !isRecord(value) ||
    sha256CanonicalJson(value) !== PINNED_COGNITIVE_POLICY_SHA256 ||
    value.policy_id !== PINNED_COGNITIVE_POLICY_ID ||
    value.provider_id !== PINNED_MODEL_PROVIDER ||
    value.model !== PINNED_MODEL ||
    value.session_reasoning_effort !== PINNED_REASONING_EFFORT ||
    value.codex_app_server_version !== PINNED_CODEX_VERSION
  ) {
    throw new Error('RH cognitive execution policy differs from the pinned model/runtime values')
  }
  return value
}

function loadMissionModelProjection(projectionPath: string, expectedContractSha256: string): MissionModelProjection {
  requireRootOwnedImmutablePath(projectionPath, 'file', 'RH Mission model projection')
  const value = readJsonFile(projectionPath, 'RH Mission model projection')
  if (!isRecord(value)) {
    throw new Error('RH Mission model projection must be an object')
  }
  requireExactKeys(
    value,
    [
      'schema_version',
      'contract_schema_version',
      'contract_sha256',
      'input_schema_sha256',
      'allowed_operations',
      'input_schema',
      'result_schemas',
    ],
    'RH Mission model projection',
  )
  const allowedOperations = value.allowed_operations
  const inputSchema = value.input_schema
  const inputSchemaSha256 = value.input_schema_sha256
  const resultSchemas = value.result_schemas
  if (
    value.schema_version !== MODEL_PROJECTION_SCHEMA_VERSION ||
    value.contract_schema_version !== OPERATION_CONTRACT_SCHEMA_VERSION ||
    value.contract_sha256 !== expectedContractSha256 ||
    !SHA256.test(expectedContractSha256) ||
    !SHA256.test(String(inputSchemaSha256)) ||
    !Array.isArray(allowedOperations) ||
    canonicalJson(allowedOperations) !== canonicalJson(REQUIRED_OPERATIONS) ||
    !isRecord(inputSchema) ||
    !isRecord(resultSchemas)
  ) {
    throw new Error('RH Mission model projection differs from the pinned owner contract')
  }
  requireExactKeys(resultSchemas, REQUIRED_OPERATIONS, 'RH Mission model result schemas')
  if (Object.values(resultSchemas).some((schema) => !isRecord(schema))) {
    throw new Error('RH Mission model result schemas differ from the pinned owner contract')
  }
  if (sha256CanonicalJson(inputSchema) !== inputSchemaSha256) {
    throw new Error('RH Mission model projection input schema digest is invalid')
  }
  return {
    schemaVersion: MODEL_PROJECTION_SCHEMA_VERSION,
    contractSchemaVersion: OPERATION_CONTRACT_SCHEMA_VERSION,
    contractSha256: expectedContractSha256,
    inputSchemaSha256,
    allowedOperations: [...allowedOperations] as string[],
    inputSchema,
    resultSchemas: Object.fromEntries(
      REQUIRED_OPERATIONS.map((operation) => [operation, resultSchemas[operation] as Record<string, unknown>]),
    ),
  }
}

function deterministicIdentity(missionId: string, releaseSha: string): string {
  return createHash('sha256').update(`${missionId}\0${releaseSha}`, 'utf8').digest('hex')
}

export function qualificationIdForRelease(missionId: string, releaseSha: string): string {
  return `qualification.rh-mission.${deterministicIdentity(missionId, releaseSha).slice(0, 32)}`
}

export function readMissionHostConfig(
  missionIdInput: string,
  overrides: MissionHostPathOverrides = {},
): MissionHostConfig {
  const missionId = missionIdInput.trim()
  if (!MISSION_ID.test(missionId) || missionId === '.' || missionId === '..') {
    throw new Error('mission_id contains unsupported characters')
  }
  const repoRoot = requireAbsolutePath(overrides.repoRoot ?? DEFAULT_REPO_ROOT, 'RH Mission repo root')
  const missionWorkspaceRoot = requireAbsolutePath(
    overrides.missionWorkspaceRoot ?? path.join(DEFAULT_WORKSPACE_ROOT, missionId),
    'RH Mission workspace root',
  )
  const goalsRoot = requireAbsolutePath(overrides.goalsRoot ?? DEFAULT_GOALS_ROOT, 'RH Goal workspaces root')
  const runtimeDir = requireAbsolutePath(
    overrides.runtimeDir ?? path.join(DEFAULT_RUNTIME_ROOT, missionId),
    'RH Mission runtime directory',
  )
  const lockPath = requireAbsolutePath(
    overrides.lockPath ?? DEFAULT_RUNTIME_LOCK_PATH,
    'RH Mission global runtime lock',
  )
  const pythonPath = requireAbsolutePath(overrides.pythonPath ?? DEFAULT_PYTHON_PATH, 'Python executable')
  const codexCliPath = requireAbsolutePath(overrides.codexCliPath ?? DEFAULT_CODEX_CLI_PATH, 'Codex executable')
  const releaseRecordPath = path.join(repoRoot, RELEASE_RECORD_NAME)
  const missionScriptPath = path.join(repoRoot, 'scripts', 'tools', 'rh_mission.py')
  const serviceEntrypointPath = path.join(repoRoot, ...SERVICE_ENTRYPOINT_RELATIVE_PATH.split('/'))

  requireRootOwnedImmutablePath(repoRoot, 'directory', 'RH Mission release root')
  if (process.platform !== 'win32' && fs.realpathSync.native(repoRoot) !== repoRoot) {
    throw new Error('RH Mission release root must be its exact non-symlinked release path')
  }
  requireExisting(missionWorkspaceRoot, 'directory', 'RH Mission workspace root')
  requireExisting(pythonPath, 'file', 'Python executable')
  requireExisting(codexCliPath, 'file', 'Codex executable')
  requireRootOwnedImmutablePath(missionScriptPath, 'file', 'RH Mission bridge')
  requireRootOwnedImmutablePath(serviceEntrypointPath, 'file', 'RH Mission Host entrypoint')

  const releaseRecord = loadReleaseRecord(releaseRecordPath)
  if (releaseRecord.codexVersion !== PINNED_CODEX_VERSION) {
    throw new Error('RH Mission release record differs from the pinned Codex runtime version')
  }
  if (path.basename(repoRoot) !== releaseRecord.releaseSha) {
    throw new Error('RH Mission release root does not name the release recorded by the root-owned record')
  }
  const runtimeContractPath = path.join(repoRoot, ...releaseRecord.runtimeContractPath.split('/'))
  const cognitivePolicyPath = path.join(repoRoot, ...COGNITIVE_POLICY_RELATIVE_PATH.split('/'))
  const missionSeedPath = path.join(repoRoot, ...releaseRecord.missionSeedPath.split('/'))
  const missionModelProjectionPath = path.join(repoRoot, releaseRecord.modelProjectionPath)
  const runtimeContract = loadRuntimeContract(runtimeContractPath, releaseRecord.runtimeContractSha256)
  loadCognitivePolicy(cognitivePolicyPath)
  requireRootOwnedImmutablePath(missionSeedPath, 'file', 'RH autonomous Mission genesis seed')
  const missionModelProjection = loadMissionModelProjection(
    missionModelProjectionPath,
    releaseRecord.operationContractSha256,
  )
  if (
    fileSha256(serviceEntrypointPath) !== releaseRecord.entrypointSha256 ||
    fileSha256(missionSeedPath) !== releaseRecord.missionSeedSha256 ||
    fileSha256(missionModelProjectionPath) !== releaseRecord.modelProjectionSha256
  ) {
    throw new Error('RH Mission installed release files differ from the root-owned release record')
  }
  if (
    pathsOverlap(goalsRoot, missionWorkspaceRoot) ||
    pathsOverlap(goalsRoot, repoRoot) ||
    pathsOverlap(goalsRoot, runtimeDir) ||
    pathsOverlap(missionWorkspaceRoot, repoRoot) ||
    pathsOverlap(missionWorkspaceRoot, runtimeDir) ||
    pathsOverlap(runtimeDir, repoRoot)
  ) {
    throw new Error('RH Mission release, owner workspace, Goal workspaces, and runtime paths must not overlap')
  }

  const identityDigest = deterministicIdentity(missionId, releaseRecord.releaseSha)
  return {
    repoRoot,
    releaseSha: releaseRecord.releaseSha,
    releaseRecordPath,
    releaseRecord,
    serviceEntrypointPath,
    runtimeContractPath,
    runtimeContractSha256: releaseRecord.runtimeContractSha256,
    cognitivePolicyPath,
    missionWorkspaceRoot,
    goalsRoot,
    runtimeDir,
    statePath: path.join(runtimeDir, 'mission-host-state.json'),
    lockPath,
    pythonPath,
    codexCliPath,
    missionScriptPath,
    missionModelProjectionPath,
    missionModelProjection,
    projectId: runtimeContract.project_id,
    missionId,
    qualificationId: qualificationIdForRelease(missionId, releaseRecord.releaseSha),
    objective: runtimeContract.objective,
    tokenBudget: runtimeContract.resource_limits.token_budget,
    wallClockMs: runtimeContract.resource_limits.wall_clock_ms,
    maxConcurrentSubagents: runtimeContract.resource_limits.max_concurrent_subagents,
    maxCompletedEpochs: runtimeContract.resource_limits.max_completed_epochs,
    pollIntervalMs: runtimeContract.resource_limits.poll_interval_ms,
    bridgeTimeoutMs: runtimeContract.resource_limits.bridge_timeout_ms,
    permissionProfileId: `rh-mission-linux-${releaseRecord.releaseSha}-${identityDigest.slice(0, 16)}`,
    disabledMcpServerNames: [...runtimeContract.disabled_mcp_server_names],
    syntheticDisabledMcpServerNames: [...runtimeContract.synthetic_disabled_mcp_server_names],
    expectedModelProvider: PINNED_MODEL_PROVIDER,
    expectedModel: PINNED_MODEL,
    reasoningEffort: PINNED_REASONING_EFFORT,
    cognitivePolicyId: PINNED_COGNITIVE_POLICY_ID,
    policyCanonicalSha256: PINNED_COGNITIVE_POLICY_SHA256,
  }
}

function requiredEnvironmentValue(env: NodeJS.ProcessEnv, key: string): string {
  const value = env[key]
  if (value === undefined) {
    throw new Error(`Missing required RH Mission Host launch binding: ${key}`)
  }
  return requiredText(value, key)
}

function assertSamePath(actual: string, expected: string, label: string): void {
  if (requireAbsolutePath(actual, label) !== path.resolve(expected)) {
    throw new Error(`${label} differs from the path derived and verified by the Mission Host`)
  }
}

/** Consume only the root-owned launch identity/path binding; all semantic values come from the owner contract. */
export function readMissionHostConfigFromEnvironment(
  env: NodeJS.ProcessEnv = process.env,
  executableOverrides: Pick<MissionHostPathOverrides, 'pythonPath' | 'codexCliPath'> = {},
): MissionHostConfig {
  const missionId = requiredEnvironmentValue(env, 'RH_MISSION_HOST_MISSION_ID')
  const expectedPythonPath = executableOverrides.pythonPath ?? DEFAULT_PYTHON_PATH
  const expectedCodexCliPath = executableOverrides.codexCliPath ?? DEFAULT_CODEX_CLI_PATH
  const suppliedPythonPath = requiredEnvironmentValue(env, 'RH_MISSION_HOST_PYTHON_PATH')
  const suppliedCodexCliPath = requiredEnvironmentValue(env, 'RH_MISSION_HOST_CODEX_CLI_PATH')
  assertSamePath(suppliedPythonPath, expectedPythonPath, 'RH_MISSION_HOST_PYTHON_PATH')
  assertSamePath(suppliedCodexCliPath, expectedCodexCliPath, 'RH_MISSION_HOST_CODEX_CLI_PATH')
  const config = readMissionHostConfig(missionId, {
    repoRoot: requiredEnvironmentValue(env, 'RH_MISSION_HOST_REPO_ROOT'),
    missionWorkspaceRoot: requiredEnvironmentValue(env, 'RH_MISSION_HOST_WORKSPACE_ROOT'),
    runtimeDir: requiredEnvironmentValue(env, 'RH_MISSION_HOST_RUNTIME_DIR'),
    lockPath: requiredEnvironmentValue(env, 'RH_MISSION_RUNTIME_LOCK'),
    pythonPath: suppliedPythonPath,
    codexCliPath: suppliedCodexCliPath,
  })
  if (requiredEnvironmentValue(env, 'RH_MISSION_HOST_RELEASE_COMMIT') !== config.releaseSha) {
    throw new Error('RH_MISSION_HOST_RELEASE_COMMIT differs from the root-owned release record')
  }
  assertSamePath(
    requiredEnvironmentValue(env, 'RH_MISSION_HOST_RELEASE_RECORD_PATH'),
    config.releaseRecordPath,
    'RH_MISSION_HOST_RELEASE_RECORD_PATH',
  )
  assertSamePath(
    requiredEnvironmentValue(env, 'RH_MISSION_HOST_RUNTIME_CONTRACT_PATH'),
    config.runtimeContractPath,
    'RH_MISSION_HOST_RUNTIME_CONTRACT_PATH',
  )
  assertSamePath(
    requiredEnvironmentValue(env, 'RH_MISSION_HOST_MODEL_PROJECTION_PATH'),
    config.missionModelProjectionPath,
    'RH_MISSION_HOST_MODEL_PROJECTION_PATH',
  )
  return config
}

export function verifyPinnedRelease(config: MissionHostConfig): void {
  requireRootOwnedImmutablePath(config.repoRoot, 'directory', 'RH Mission release root')
  const record = loadReleaseRecord(config.releaseRecordPath)
  if (
    canonicalJson(record) !== canonicalJson(config.releaseRecord) ||
    path.basename(config.repoRoot) !== record.releaseSha ||
    fileSha256(config.serviceEntrypointPath) !== record.entrypointSha256 ||
    fileSha256(path.join(config.repoRoot, ...record.missionSeedPath.split('/'))) !== record.missionSeedSha256 ||
    fileSha256(config.missionModelProjectionPath) !== record.modelProjectionSha256 ||
    fileSha256(config.runtimeContractPath) !== record.runtimeContractSha256 ||
    record.operationContractSha256 !== config.missionModelProjection.contractSha256
  ) {
    throw new Error('RH Mission release verification changed after configuration load')
  }
  loadRuntimeContract(config.runtimeContractPath, record.runtimeContractSha256)
  loadCognitivePolicy(config.cognitivePolicyPath)
  loadMissionModelProjection(config.missionModelProjectionPath, record.operationContractSha256)
}

function loadVerifiedReleaseSibling(
  config: MissionHostConfig,
  releaseSha: string,
): MissionReleaseRecord {
  const releasesRoot = path.dirname(config.repoRoot)
  const releaseRoot = path.join(releasesRoot, releaseSha)
  if (path.dirname(releaseRoot) !== releasesRoot || path.basename(releaseRoot) !== releaseSha) {
    throw new Error('RH Mission compatible release resolved outside the immutable releases root')
  }
  requireRootOwnedImmutablePath(releaseRoot, 'directory', 'RH Mission compatible release root')
  if (process.platform !== 'win32' && fs.realpathSync.native(releaseRoot) !== releaseRoot) {
    throw new Error('RH Mission compatible release root must be its exact non-symlinked release path')
  }

  const releaseRecordPath = path.join(releaseRoot, RELEASE_RECORD_NAME)
  const releaseRecord = loadReleaseRecord(releaseRecordPath)
  if (releaseRecord.releaseSha !== releaseSha) {
    throw new Error('RH Mission compatible release record differs from its immutable sibling identity')
  }
  const entrypointPath = path.join(
    releaseRoot,
    ...SERVICE_ENTRYPOINT_RELATIVE_PATH.split('/'),
  )
  const runtimeContractPath = path.join(
    releaseRoot,
    ...releaseRecord.runtimeContractPath.split('/'),
  )
  const missionSeedPath = path.join(
    releaseRoot,
    ...releaseRecord.missionSeedPath.split('/'),
  )
  const projectionPath = path.join(releaseRoot, releaseRecord.modelProjectionPath)
  const cognitivePolicyPath = path.join(
    releaseRoot,
    ...COGNITIVE_POLICY_RELATIVE_PATH.split('/'),
  )

  for (const [filePath, expectedSha256, label] of [
    [entrypointPath, releaseRecord.entrypointSha256, 'entrypoint'],
    [runtimeContractPath, releaseRecord.runtimeContractSha256, 'runtime contract'],
    [missionSeedPath, releaseRecord.missionSeedSha256, 'Mission seed'],
    [projectionPath, releaseRecord.modelProjectionSha256, 'model projection'],
  ] as const) {
    requireRootOwnedImmutablePath(filePath, 'file', `RH Mission compatible release ${label}`)
    if (fileSha256(filePath) !== expectedSha256) {
      throw new Error(`RH Mission compatible release ${label} differs from its root-owned release record`)
    }
  }

  loadRuntimeContract(runtimeContractPath, releaseRecord.runtimeContractSha256)
  loadMissionModelProjection(projectionPath, releaseRecord.operationContractSha256)
  loadCognitivePolicy(cognitivePolicyPath)
  return releaseRecord
}

export function verifyCompatibleReleaseTransition(
  config: MissionHostConfig,
  fromReleaseSha: string,
  toReleaseSha: string,
): CompatiblePredecessorRelease {
  const supportedEdge =
    (fromReleaseSha === PROVISIONAL_V1_PREDECESSOR_RELEASE_SHA &&
      toReleaseSha === PROVISIONAL_V2_PREDECESSOR_RELEASE_SHA) ||
    (fromReleaseSha === PROVISIONAL_V2_PREDECESSOR_RELEASE_SHA &&
      toReleaseSha === PROVISIONAL_V3_PREDECESSOR_RELEASE_SHA) ||
    (fromReleaseSha === PROVISIONAL_V3_PREDECESSOR_RELEASE_SHA &&
      toReleaseSha === config.releaseSha)
  if (
    !supportedEdge ||
    !RELEASE_SHA.test(fromReleaseSha) ||
    !RELEASE_SHA.test(toReleaseSha) ||
    fromReleaseSha === toReleaseSha ||
    path.basename(config.repoRoot) !== config.releaseSha
  ) {
    throw new Error('RH Mission release transition is not one supported immutable recovery edge')
  }

  verifyPinnedRelease(config)
  const fromRecord =
    fromReleaseSha === config.releaseSha
      ? config.releaseRecord
      : loadVerifiedReleaseSibling(config, fromReleaseSha)
  const toRecord =
    toReleaseSha === config.releaseSha
      ? config.releaseRecord
      : loadVerifiedReleaseSibling(config, toReleaseSha)

  const compatibility = {
    schemaVersion: 'workstation_control.rh_mission_release_compatibility.v1',
    fromReleaseSha,
    toReleaseSha,
    codexVersion: toRecord.codexVersion,
    servicePackage: toRecord.servicePackage,
    runtimeContractSha256: toRecord.runtimeContractSha256,
    missionSeedSha256: toRecord.missionSeedSha256,
    operationContractSha256: toRecord.operationContractSha256,
    modelProjectionSha256: toRecord.modelProjectionSha256,
    cognitivePolicyId: config.cognitivePolicyId,
    cognitivePolicyCanonicalSha256: config.policyCanonicalSha256,
    modelProvider: config.expectedModelProvider,
    model: config.expectedModel,
    reasoningEffort: config.reasoningEffort,
  }
  if (
    fromRecord.codexVersion !== compatibility.codexVersion ||
    fromRecord.servicePackage !== compatibility.servicePackage ||
    fromRecord.runtimeContractSha256 !== compatibility.runtimeContractSha256 ||
    fromRecord.missionSeedSha256 !== compatibility.missionSeedSha256 ||
    fromRecord.operationContractSha256 !== compatibility.operationContractSha256 ||
    fromRecord.modelProjectionSha256 !== compatibility.modelProjectionSha256
  ) {
    throw new Error('RH Mission predecessor release is not contract-compatible with the destination release')
  }

  return {
    fromReleaseSha,
    toReleaseSha,
    compatibilityDigest: sha256CanonicalJson(compatibility),
  }
}

export function verifyCompatiblePredecessorRelease(
  config: MissionHostConfig,
  predecessorReleaseSha: string,
): CompatiblePredecessorRelease {
  return verifyCompatibleReleaseTransition(config, predecessorReleaseSha, config.releaseSha)
}

function pidAlive(pid: number): boolean {
  try {
    process.kill(pid, 0)
    return true
  } catch (error) {
    return (error as NodeJS.ErrnoException).code === 'EPERM'
  }
}

export async function acquireRuntimeLock(lockPath: string, releaseSha: string): Promise<RuntimeLock> {
  await fs.promises.mkdir(path.dirname(lockPath), { recursive: true, mode: 0o700 })
  const token = randomUUID()
  const payload = `${JSON.stringify({ pid: process.pid, token, releaseSha, startedAt: new Date().toISOString() })}\n`

  const create = async (): Promise<void> => {
    const handle = await fs.promises.open(lockPath, 'wx', 0o600)
    try {
      await handle.writeFile(payload, 'utf8')
      await handle.sync()
    } finally {
      await handle.close()
    }
  }

  try {
    await create()
  } catch (error) {
    if ((error as NodeJS.ErrnoException).code !== 'EEXIST') {
      throw error
    }
    let existing: unknown
    try {
      existing = JSON.parse(await fs.promises.readFile(lockPath, 'utf8'))
    } catch (readError) {
      throw new Error('RH Mission runtime lock exists but is unreadable', { cause: readError })
    }
    const pid = isRecord(existing) ? existing.pid : null
    if (!Number.isSafeInteger(pid) || (pid as number) <= 0 || pidAlive(pid as number)) {
      throw new Error('another RH Mission Host process owns the runtime lock')
    }
    const stalePath = `${lockPath}.stale.${pid}.${Date.now()}`
    await fs.promises.rename(lockPath, stalePath)
    await create()
  }

  let released = false
  return {
    path: lockPath,
    async release(): Promise<void> {
      if (released) {
        return
      }
      const current = JSON.parse(await fs.promises.readFile(lockPath, 'utf8')) as unknown
      if (!isRecord(current) || current.token !== token || current.pid !== process.pid) {
        throw new Error('RH Mission runtime lock ownership changed before release')
      }
      await fs.promises.unlink(lockPath)
      released = true
    },
  }
}

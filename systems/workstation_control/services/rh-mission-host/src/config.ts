import { createHash, randomUUID } from 'node:crypto'
import fs from 'node:fs'
import path from 'node:path'
import { fileURLToPath } from 'node:url'

export const PINNED_MODEL_PROVIDER = 'openai' as const
export const PINNED_MODEL = 'gpt-5.6-sol' as const
export const PINNED_REASONING_EFFORT = 'ultra' as const
export const PINNED_CODEX_CLI_VERSION = '0.149.1' as const
export const RH_PROJECT_ID = 'project.riemann_hypothesis' as const
export const RH_MISSION_POLL_INTERVAL_MS = 2000 as const
export const RH_MISSION_TRUSTED_MCP_SERVER_IDS: readonly string[] = []
export const RH_MISSION_TRUSTED_APP_IDS: readonly string[] = []

const MODEL_PROJECTION_SCHEMA_VERSION = 'mathematical_research.mission_model_projection.v2'
const MODEL_USAGE_SCHEMA_VERSION = 'mathematical_research.mission_model_usage.v1'
const SEMANTIC_REQUEST_SCHEMA_VERSION = 'mathematical_research.mission_semantic_request.v1'
const MODEL_USAGE_OPERATION = 'usage'
const MODEL_PROJECTION_NAME = '.vector-mosaic-rh-mission-model-projection.json'
const MISSION_SEED_RELATIVE_PATH =
  'systems/mathematical_research/contracts/rh_autonomous_mission_seed.v1.json'
const SERVICE_ENTRYPOINT_RELATIVE_PATH =
  'systems/workstation_control/services/rh-mission-host/dist/main.js'
export const PINNED_MODEL_CATALOG_RELATIVE_PATH =
  `systems/workstation_control/services/rh-mission-host/assets/codex-model-catalog.${PINNED_CODEX_CLI_VERSION}.json`
const REQUIRED_OPERATIONS = [
  'orient',
  'retrieve',
  'record_context',
  'interpret_material',
  'record_candidate',
  'record_branch',
  'synthesize',
  'record_strategy',
  'checkpoint',
] as const
const RELEASE_SHA = /^[0-9a-f]{40}$/
const MISSION_ID = /^[A-Za-z0-9][A-Za-z0-9._:-]*$/
const DEFAULT_WORKSPACE_ROOT = '/example/research-state/rh-mission/projects'
const DEFAULT_GOALS_ROOT = '/example/research-state/rh-mission/goals'
const DEFAULT_RUNTIME_ROOT = '/example/research-state/rh-mission/runtime'
const DEFAULT_CODEX_HOME = '/example/research-state/rh-mission/codex-home'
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

export interface MissionModelProjection {
  inputSchema: Record<string, unknown>
  semanticRequestSchemaVersion: typeof SEMANTIC_REQUEST_SCHEMA_VERSION
  usageIndex: Record<string, unknown>
  operationGuides: Readonly<Record<string, Record<string, unknown>>>
}

export interface MissionHostConfig {
  repoRoot: string
  releaseSha: string
  serviceEntrypointPath: string
  missionWorkspaceRoot: string
  goalsRoot: string
  runtimeDir: string
  codexHome: string
  statePath: string
  lockPath: string
  pythonPath: string
  codexCliPath: string
  modelCatalogPath: string
  missionScriptPath: string
  missionModelProjectionPath: string
  missionModelProjection: MissionModelProjection
  projectId: string
  missionId: string
  pollIntervalMs: number
  permissionProfileId: string
  trustedMcpServerIds: readonly string[]
  trustedAppIds: readonly string[]
  expectedCliVersion: typeof PINNED_CODEX_CLI_VERSION
  expectedModelProvider: typeof PINNED_MODEL_PROVIDER
  expectedModel: typeof PINNED_MODEL
  reasoningEffort: typeof PINNED_REASONING_EFFORT
}

/** Direct overrides exist for focused tests; production paths come from the constrained dispatcher environment. */
export interface MissionHostPathOverrides {
  repoRoot?: string
  missionWorkspaceRoot?: string
  goalsRoot?: string
  runtimeDir?: string
  codexHome?: string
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

function loadMissionModelProjection(projectionPath: string): MissionModelProjection {
  requireRootOwnedImmutablePath(projectionPath, 'file', 'RH Mission model projection')
  const value = readJsonFile(projectionPath, 'RH Mission model projection')
  if (!isRecord(value)) {
    throw new Error('RH Mission model projection must be an object')
  }
  const allowedOperations = value.allowed_operations
  const inputSchema = value.input_schema
  const usage = value.usage
  requireExactKeys(
    value,
    ['allowed_operations', 'input_schema', 'schema_version', 'semantic_request_schema_version', 'usage'],
    'RH Mission model projection',
  )
  if (
    value.schema_version !== MODEL_PROJECTION_SCHEMA_VERSION ||
    value.semantic_request_schema_version !== SEMANTIC_REQUEST_SCHEMA_VERSION ||
    !Array.isArray(allowedOperations) ||
    canonicalJson(allowedOperations) !== canonicalJson(REQUIRED_OPERATIONS) ||
    !isRecord(inputSchema) ||
    !isRecord(usage)
  ) {
    throw new Error('RH Mission model projection differs from the pinned owner contract')
  }
  requireExactKeys(usage, ['index', 'operation_guides'], 'RH Mission model usage projection')
  const usageIndex = usage.index
  const operationGuides = usage.operation_guides
  if (!isRecord(usageIndex) || !isRecord(operationGuides)) {
    throw new Error('RH Mission model usage projection differs from the pinned owner contract')
  }
  requireExactKeys(operationGuides, REQUIRED_OPERATIONS, 'RH Mission model operation guides')
  if (
    usageIndex.schema_version !== MODEL_USAGE_SCHEMA_VERSION ||
    usageIndex.tool !== 'rh_mission' ||
    usageIndex.status !== 'ok' ||
    usageIndex.semantic_operation_count !== REQUIRED_OPERATIONS.length ||
    !Array.isArray(usageIndex.operations)
  ) {
    throw new Error('RH Mission model usage index differs from the pinned owner contract')
  }
  const properties = inputSchema.properties
  if (!isRecord(properties)) {
    throw new Error('RH Mission model front door differs from the compact command grammar')
  }
  requireExactKeys(properties, ['operation', 'input'], 'RH Mission model front-door properties')
  if (
    inputSchema.type !== 'object' ||
    inputSchema.additionalProperties !== false ||
    'oneOf' in inputSchema ||
    !isRecord(properties.operation) ||
    !isRecord(properties.input) ||
    canonicalJson(properties.operation.enum) !== canonicalJson([MODEL_USAGE_OPERATION, ...REQUIRED_OPERATIONS]) ||
    properties.input.type !== 'object' ||
    canonicalJson(inputSchema.required) !== canonicalJson(['operation', 'input'])
  ) {
    throw new Error('RH Mission model front door differs from the compact command grammar')
  }
  for (const operation of REQUIRED_OPERATIONS) {
    const guide = operationGuides[operation]
    if (
      !isRecord(guide) ||
      guide.schema_version !== MODEL_USAGE_SCHEMA_VERSION ||
      guide.tool !== 'rh_mission' ||
      guide.status !== 'ok' ||
      guide.operation !== operation ||
      !isRecord(guide.input_schema) ||
      !Array.isArray(guide.examples)
    ) {
      throw new Error(`RH Mission model guide for ${operation} differs from its owner projection`)
    }
  }
  return {
    inputSchema,
    semanticRequestSchemaVersion: SEMANTIC_REQUEST_SCHEMA_VERSION,
    usageIndex,
    operationGuides: operationGuides as Record<string, Record<string, unknown>>,
  }
}

function loadPinnedCodexModelCatalog(catalogPath: string): void {
  requireRootOwnedImmutablePath(catalogPath, 'file', 'pinned Codex model catalog')
  const value = readJsonFile(catalogPath, 'pinned Codex model catalog')
  if (!isRecord(value)) {
    throw new Error('pinned Codex model catalog must be one object')
  }
  requireExactKeys(value, ['models'], 'pinned Codex model catalog')
  const models = value.models
  if (!Array.isArray(models) || models.length !== 1 || !isRecord(models[0])) {
    throw new Error('pinned Codex model catalog must contain exactly one complete model record')
  }
  const supported = models[0].supported_reasoning_levels
  if (
    models[0].slug !== PINNED_MODEL ||
    models[0].default_reasoning_level !== PINNED_REASONING_EFFORT ||
    models[0].multi_agent_version !== 'v1' ||
    !Array.isArray(supported) ||
    supported.length !== 1 ||
    !isRecord(supported[0]) ||
    supported[0].effort !== PINNED_REASONING_EFFORT ||
    typeof supported[0].description !== 'string'
  ) {
    throw new Error('pinned Codex model catalog differs from the exact Sol/Ultra policy')
  }
}

function deterministicIdentity(missionId: string, releaseSha: string): string {
  return createHash('sha256').update(`${missionId}\0${releaseSha}`, 'utf8').digest('hex')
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
  const codexHome = requireAbsolutePath(
    overrides.codexHome ?? DEFAULT_CODEX_HOME,
    'RH Mission Codex home',
  )
  const lockPath = requireAbsolutePath(
    overrides.lockPath ?? DEFAULT_RUNTIME_LOCK_PATH,
    'RH Mission global runtime lock',
  )
  const pythonPath = requireAbsolutePath(overrides.pythonPath ?? DEFAULT_PYTHON_PATH, 'Python executable')
  const codexCliPath = requireAbsolutePath(overrides.codexCliPath ?? DEFAULT_CODEX_CLI_PATH, 'Codex executable')
  const releaseSha = path.basename(repoRoot)
  if (!RELEASE_SHA.test(releaseSha)) {
    throw new Error('RH Mission release root must be named by one exact commit')
  }
  const missionScriptPath = path.join(repoRoot, 'scripts', 'tools', 'rh_mission.py')
  const serviceEntrypointPath = path.join(repoRoot, ...SERVICE_ENTRYPOINT_RELATIVE_PATH.split('/'))
  const missionSeedPath = path.join(repoRoot, ...MISSION_SEED_RELATIVE_PATH.split('/'))
  const missionModelProjectionPath = path.join(repoRoot, MODEL_PROJECTION_NAME)
  const modelCatalogPath = path.join(repoRoot, ...PINNED_MODEL_CATALOG_RELATIVE_PATH.split('/'))

  requireRootOwnedImmutablePath(repoRoot, 'directory', 'RH Mission release root')
  if (process.platform !== 'win32' && fs.realpathSync.native(repoRoot) !== repoRoot) {
    throw new Error('RH Mission release root must be its exact non-symlinked release path')
  }
  requireExisting(missionWorkspaceRoot, 'directory', 'RH Mission workspace root')
  requireExisting(codexHome, 'directory', 'RH Mission Codex home')
  requireExisting(pythonPath, 'file', 'Python executable')
  requireExisting(codexCliPath, 'file', 'Codex executable')
  requireRootOwnedImmutablePath(missionScriptPath, 'file', 'RH Mission bridge')
  requireRootOwnedImmutablePath(serviceEntrypointPath, 'file', 'RH Mission Host entrypoint')
  requireRootOwnedImmutablePath(missionSeedPath, 'file', 'RH autonomous Mission genesis seed')
  requireRootOwnedImmutablePath(missionModelProjectionPath, 'file', 'RH Mission model projection')
  loadPinnedCodexModelCatalog(modelCatalogPath)
  const missionModelProjection = loadMissionModelProjection(missionModelProjectionPath)
  if (
    pathsOverlap(goalsRoot, missionWorkspaceRoot) ||
    pathsOverlap(goalsRoot, repoRoot) ||
    pathsOverlap(goalsRoot, runtimeDir) ||
    pathsOverlap(goalsRoot, codexHome) ||
    pathsOverlap(missionWorkspaceRoot, repoRoot) ||
    pathsOverlap(missionWorkspaceRoot, runtimeDir) ||
    pathsOverlap(missionWorkspaceRoot, codexHome) ||
    pathsOverlap(runtimeDir, repoRoot) ||
    pathsOverlap(runtimeDir, codexHome) ||
    pathsOverlap(repoRoot, codexHome)
  ) {
    throw new Error('RH Mission release, owner workspace, Goal workspaces, runtime, and Codex home paths must not overlap')
  }

  const identityDigest = deterministicIdentity(missionId, releaseSha)
  return {
    repoRoot,
    releaseSha,
    serviceEntrypointPath,
    missionWorkspaceRoot,
    goalsRoot,
    runtimeDir,
    codexHome,
    statePath: path.join(runtimeDir, 'mission-host-state.json'),
    lockPath,
    pythonPath,
    codexCliPath,
    modelCatalogPath,
    missionScriptPath,
    missionModelProjectionPath,
    missionModelProjection,
    projectId: RH_PROJECT_ID,
    missionId,
    pollIntervalMs: RH_MISSION_POLL_INTERVAL_MS,
    permissionProfileId: `rh-mission-linux-${releaseSha}-${identityDigest.slice(0, 16)}`,
    trustedMcpServerIds: RH_MISSION_TRUSTED_MCP_SERVER_IDS,
    trustedAppIds: RH_MISSION_TRUSTED_APP_IDS,
    expectedCliVersion: PINNED_CODEX_CLI_VERSION,
    expectedModelProvider: PINNED_MODEL_PROVIDER,
    expectedModel: PINNED_MODEL,
    reasoningEffort: PINNED_REASONING_EFFORT,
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
  launchPathOverrides: Pick<
    MissionHostPathOverrides,
    'pythonPath' | 'codexCliPath' | 'codexHome'
  > = {},
): MissionHostConfig {
  const missionId = requiredEnvironmentValue(env, 'RH_MISSION_HOST_MISSION_ID')
  const expectedPythonPath = launchPathOverrides.pythonPath ?? DEFAULT_PYTHON_PATH
  const expectedCodexCliPath = launchPathOverrides.codexCliPath ?? DEFAULT_CODEX_CLI_PATH
  const expectedCodexHome = launchPathOverrides.codexHome ?? DEFAULT_CODEX_HOME
  const suppliedPythonPath = requiredEnvironmentValue(env, 'RH_MISSION_HOST_PYTHON_PATH')
  const suppliedCodexCliPath = requiredEnvironmentValue(env, 'RH_MISSION_HOST_CODEX_CLI_PATH')
  const suppliedCodexHome = requiredEnvironmentValue(env, 'CODEX_HOME')
  assertSamePath(suppliedPythonPath, expectedPythonPath, 'RH_MISSION_HOST_PYTHON_PATH')
  assertSamePath(suppliedCodexCliPath, expectedCodexCliPath, 'RH_MISSION_HOST_CODEX_CLI_PATH')
  assertSamePath(suppliedCodexHome, expectedCodexHome, 'CODEX_HOME')
  const config = readMissionHostConfig(missionId, {
    repoRoot: requiredEnvironmentValue(env, 'RH_MISSION_HOST_REPO_ROOT'),
    missionWorkspaceRoot: requiredEnvironmentValue(env, 'RH_MISSION_HOST_WORKSPACE_ROOT'),
    runtimeDir: requiredEnvironmentValue(env, 'RH_MISSION_HOST_RUNTIME_DIR'),
    lockPath: requiredEnvironmentValue(env, 'RH_MISSION_RUNTIME_LOCK'),
    codexHome: suppliedCodexHome,
    pythonPath: suppliedPythonPath,
    codexCliPath: suppliedCodexCliPath,
  })
  if (requiredEnvironmentValue(env, 'RH_MISSION_HOST_RELEASE_COMMIT') !== config.releaseSha) {
    throw new Error('RH_MISSION_HOST_RELEASE_COMMIT differs from the immutable release root')
  }
  return config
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

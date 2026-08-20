import { createHash, randomUUID } from 'node:crypto'
import fs from 'node:fs'
import path from 'node:path'
import { fileURLToPath } from 'node:url'

export const PINNED_MODEL_PROVIDER = 'openai' as const
export const PINNED_MODEL = 'gpt-5.6-sol' as const
export const PINNED_REASONING_EFFORT = 'ultra' as const

const MODEL_PROJECTION_SCHEMA_VERSION = 'mathematical_research.mission_model_projection.v1'
const RUNTIME_CONTRACT_SCHEMA_VERSION = 'mathematical_research.rh_autonomous_mission_runtime.v1'
const MODEL_PROJECTION_NAME = '.vector-mosaic-rh-mission-model-projection.json'
const RUNTIME_CONTRACT_RELATIVE_PATH =
  'systems/mathematical_research/contracts/rh_autonomous_mission_runtime.v1.json'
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

const EXPECTED_RESOURCE_LIMITS = {
  token_budget: 200000,
  wall_clock_ms: 21600000,
  max_concurrent_subagents: 2,
  max_epochs_per_run: 2,
  poll_interval_ms: 2000,
  bridge_timeout_ms: 120000,
} as const

interface RuntimeContract {
  schema_version: typeof RUNTIME_CONTRACT_SCHEMA_VERSION
  project_id: 'project.riemann_hypothesis'
  objective: string
  resource_limits: typeof EXPECTED_RESOURCE_LIMITS
}

export interface MissionModelProjection {
  inputSchema: Record<string, unknown>
}

export interface MissionHostConfig {
  repoRoot: string
  releaseSha: string
  serviceEntrypointPath: string
  runtimeContractPath: string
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
  objective: string
  tokenBudget: number
  wallClockMs: number
  maxConcurrentSubagents: number
  maxEpochsPerRun: number
  pollIntervalMs: number
  bridgeTimeoutMs: number
  permissionProfileId: string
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

function loadRuntimeContract(contractPath: string): RuntimeContract {
  requireRootOwnedImmutablePath(contractPath, 'file', 'RH autonomous Mission runtime contract')
  const value = readJsonFile(contractPath, 'RH autonomous Mission runtime contract')
  if (!isRecord(value)) {
    throw new Error('RH autonomous Mission runtime contract must be one object')
  }
  requireExactKeys(
    value,
    ['schema_version', 'project_id', 'objective', 'resource_limits'],
    'RH autonomous Mission runtime contract',
  )
  if (!isRecord(value.resource_limits)) {
    throw new Error('RH autonomous Mission runtime contract has invalid resource limits')
  }
  requireExactKeys(value.resource_limits, Object.keys(EXPECTED_RESOURCE_LIMITS), 'runtime resource_limits')
  if (
    value.schema_version !== RUNTIME_CONTRACT_SCHEMA_VERSION ||
    value.project_id !== 'project.riemann_hypothesis' ||
    requiredText(value.objective, 'runtime objective') !== value.objective ||
    canonicalJson(value.resource_limits) !== canonicalJson(EXPECTED_RESOURCE_LIMITS)
  ) {
    throw new Error('RH autonomous Mission runtime contract differs from the lean operational shape or values')
  }
  return value as unknown as RuntimeContract
}

function loadMissionModelProjection(projectionPath: string): MissionModelProjection {
  requireRootOwnedImmutablePath(projectionPath, 'file', 'RH Mission model projection')
  const value = readJsonFile(projectionPath, 'RH Mission model projection')
  if (!isRecord(value)) {
    throw new Error('RH Mission model projection must be an object')
  }
  const allowedOperations = value.allowed_operations
  const inputSchema = value.input_schema
  if (
    value.schema_version !== MODEL_PROJECTION_SCHEMA_VERSION ||
    !Array.isArray(allowedOperations) ||
    canonicalJson(allowedOperations) !== canonicalJson(REQUIRED_OPERATIONS) ||
    !isRecord(inputSchema)
  ) {
    throw new Error('RH Mission model projection differs from the pinned owner contract')
  }
  return { inputSchema }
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
  const runtimeContractPath = path.join(repoRoot, ...RUNTIME_CONTRACT_RELATIVE_PATH.split('/'))
  const missionSeedPath = path.join(repoRoot, ...MISSION_SEED_RELATIVE_PATH.split('/'))
  const missionModelProjectionPath = path.join(repoRoot, MODEL_PROJECTION_NAME)

  requireRootOwnedImmutablePath(repoRoot, 'directory', 'RH Mission release root')
  if (process.platform !== 'win32' && fs.realpathSync.native(repoRoot) !== repoRoot) {
    throw new Error('RH Mission release root must be its exact non-symlinked release path')
  }
  requireExisting(missionWorkspaceRoot, 'directory', 'RH Mission workspace root')
  requireExisting(pythonPath, 'file', 'Python executable')
  requireExisting(codexCliPath, 'file', 'Codex executable')
  requireRootOwnedImmutablePath(missionScriptPath, 'file', 'RH Mission bridge')
  requireRootOwnedImmutablePath(serviceEntrypointPath, 'file', 'RH Mission Host entrypoint')
  requireRootOwnedImmutablePath(runtimeContractPath, 'file', 'RH autonomous Mission runtime contract')
  requireRootOwnedImmutablePath(missionSeedPath, 'file', 'RH autonomous Mission genesis seed')
  requireRootOwnedImmutablePath(missionModelProjectionPath, 'file', 'RH Mission model projection')
  const runtimeContract = loadRuntimeContract(runtimeContractPath)
  const missionModelProjection = loadMissionModelProjection(missionModelProjectionPath)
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

  const identityDigest = deterministicIdentity(missionId, releaseSha)
  return {
    repoRoot,
    releaseSha,
    serviceEntrypointPath,
    runtimeContractPath,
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
    objective: runtimeContract.objective,
    tokenBudget: runtimeContract.resource_limits.token_budget,
    wallClockMs: runtimeContract.resource_limits.wall_clock_ms,
    maxConcurrentSubagents: runtimeContract.resource_limits.max_concurrent_subagents,
    maxEpochsPerRun: runtimeContract.resource_limits.max_epochs_per_run,
    pollIntervalMs: runtimeContract.resource_limits.poll_interval_ms,
    bridgeTimeoutMs: runtimeContract.resource_limits.bridge_timeout_ms,
    permissionProfileId: `rh-mission-linux-${releaseSha}-${identityDigest.slice(0, 16)}`,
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

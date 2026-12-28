import { createHash, randomUUID } from 'node:crypto'
import fs from 'node:fs'
import path from 'node:path'
import { fileURLToPath } from 'node:url'
import type { GoalProcessConfig } from '../../../packages/codex-thread-core/dist/index.js'
import { COLLATZ_PROJECT_ID, RH_PROJECT_ID, scientificProject, scientificProjectIds } from './scientific-project.js'
import type { RhObservationStoreLimits } from './observation-store.js'

export type ModelProvider = 'openai' | 'antigravity'
export type ModelRuntime = 'codex' | 'agy_acp'
export type AgyAuthMode = 'oauth_personal' | 'agent_platform' | 'gemini_api_key'

export const SUPPORTED_MODEL_PROVIDER_RUNTIMES: Readonly<Record<ModelProvider, ModelRuntime>> = {
  openai: 'codex',
  antigravity: 'agy_acp',
}

export type Role1CollaborationPolicy =
  | Readonly<{ mode: 'solo' }>
  | Readonly<{
      mode: 'paired'
      peer_provider: ModelProvider
      peer_runtime: ModelRuntime
      peer_model: string
      peer_reasoning_effort: string
      max_rounds: number
      on_peer_unavailable: 'pause_role1' | 'degrade_to_solo_with_notice'
    }>

export interface PeerRuntimeProfile {
  provider: ModelProvider
  runtime: ModelRuntime
  model: string
  reasoning_effort: string
  native_cli_version: string
  catalog_relative_path?: string
  catalog_sha256?: string
  agy_cli_relative_path?: string
  agy_cli_sha256?: string
}

export const PINNED_MODEL_PROVIDER = 'openai' as const
export const PINNED_MODEL = 'gpt-6.3-astra' as const
export const PINNED_REASONING_EFFORT = 'ultra' as const
export const PINNED_CODEX_CLI_VERSION = '0.177.4' as const
export { RH_PROJECT_ID } from './scientific-project.js'
export const RH_MISSION_POLL_INTERVAL_MS = 2000 as const
export const RH_MISSION_TRUSTED_MCP_SERVER_IDS: readonly string[] = []
export const RH_MISSION_TRUSTED_APP_IDS: readonly string[] = []

const HOST_MODEL_PROJECTION_SCHEMA_VERSION = 'mathematical_research.mission_host_model_projection.v1'
const MODEL_PROJECTION_SCHEMA_VERSION = 'mathematical_research.mission_model_projection.v2'
const MODEL_USAGE_SCHEMA_VERSION = 'mathematical_research.mission_model_usage.v1'
const SEMANTIC_REQUEST_SCHEMA_VERSION = 'mathematical_research.mission_semantic_request.v1'
const MODEL_USAGE_OPERATION = 'usage'
const SERVICE_ENTRYPOINT_RELATIVE_PATH =
  'systems/workstation_control/services/rh-mission-host/dist/main.js'
export const PINNED_MODEL_CATALOG_RELATIVE_PATH =
  `systems/workstation_control/services/rh-mission-host/assets/codex-model-catalog.${PINNED_CODEX_CLI_VERSION}.json`
export const MODEL_RUNTIME_PROFILE_V3_RELATIVE_PATH =
  'systems/workstation_control/services/rh-mission-host/assets/model-runtime-profile.v3.json'
export const MODEL_RUNTIME_PROFILE_RELATIVE_PATH =
  'systems/workstation_control/services/rh-mission-host/assets/model-runtime-profile.v2.json'
const LEGACY_MODEL_RUNTIME_PROFILE_RELATIVE_PATH =
  'systems/workstation_control/services/rh-mission-host/assets/model-runtime-profile.v1.json'
const SELECTABLE_REASONING_EFFORTS = ['low', 'medium', 'high', 'xhigh', 'max', 'ultra', 'persistent'] as const
const SELECTABLE_REASONING_EFFORTS_V3 = ['minimal', 'low', 'medium', 'high', 'xhigh', 'max', 'ultra', 'persistent'] as const
export const RELEASE_CODEX_CLI_RELATIVE_PATH =
  'systems/workstation_control/services/rh-mission-host/runtime/codex'
const NATIVE_CODEX_PATCH_RELATIVE_PATH =
  'systems/workstation_control/ops/native_codex/inherit_dynamic_tools.patch'
const NATIVE_MANAGED_PATCH_ID = 'rh-managed-participant-control-v1'
const NATIVE_MANAGED_PATCH_NAME = 'managed_participant_control.patch'
const NATIVE_MANAGED_REGRESSION_NAME = 'managed_participant_control_and_custody'
const NATIVE_MANAGED_REGRESSION_FILE = 'verify_managed_participant_control.py'
const NATIVE_MANAGED_REGRESSION_CASE_COUNT = 2
const NATIVE_MANAGED_REGRESSION_CASES = ['non_tty_fence_and_custody', 'pty_fence_and_custody'] as const
const NATIVE_RUNTIME_POLICY_PATCH_ID = 'rh-managed-runtime-policy-input-v1'
const NATIVE_RUNTIME_POLICY_PATCH_NAME = 'runtime_policy_input.patch'
const NATIVE_ADMISSION_PATCHES = [
  ['overload', 'rh-overload-recovery-v1', 'overload_recovery.patch'],
  ['inference', 'rh-inference-admission-v1', 'inference_admission.patch'],
] as const
const NATIVE_RUNTIME_POLICY_INPUT = {
  version: 1, status: 'passed', actors: ['other', 'target'],
  canonical_developer_messages: 2, provider_developer_observations: 2,
  reconcile_no_duplicates: true, kind_mismatch_rejections: 6,
  held_provider_requests: 0, legacy_user_role_verified: true,
} as const
const NATIVE_ULTRA_PATCH_ID = 'rh-ultra-effort-fail-closed-v1'
const NATIVE_ULTRA_PATCH_NAME = 'ultra_effort_fail_closed.patch'
const NATIVE_ULTRA_REGRESSION_NAME = 'ultra_effort_fail_closed'
const NATIVE_ULTRA_REGRESSION_FILE = 'verify_ultra_effort.py'
const NATIVE_ULTRA_EFFORT_POLICY = 'explicit_catalog_mapping_no_fallback_v1'
const NATIVE_HELPER_PATCH_ID = 'rh_native_helper_family_custody_v1'
const NATIVE_HELPER_PATCH_NAME = 'native_helper_lifecycle.patch'
const NATIVE_HELPER_REGRESSION_NAME = 'native-helper-lifecycle'
const NATIVE_HELPER_REGRESSION_FILE = 'verify_native_helper_lifecycle.mjs'
const NATIVE_HELPER_POLICY = 'parent_owned_family_custody_v1'
const NATIVE_HELPER_REASONING_POLICIES = [
  { rootEffort: 'ultra', helperEffort: 'ultra' }, { rootEffort: 'ultra', helperEffort: 'max' },
] as const
const NATIVE_HELPER_COLD_RECOVERY = { case: 'helper_interrupt_and_resume', helperEffort: 'max' } as const
const NATIVE_HELPER_REGRESSION_CASES = [
  'child_inherits_before_first_inference', 'held_family_blocks_child_inference',
  'held_family_blocks_child_tools', 'late_spawn_joins_held_family', 'child_has_distinct_custody',
  'child_command_and_code_mode_custody', 'helper_interrupt_and_resume', 'family_quiescence_census',
] as const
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
const CLOSEOUT_OPERATIONS = ['record_strategy', 'checkpoint'] as const
const RESEARCH_READ_MODES = ['usage', 'retrieve'] as const
const RESEARCH_READ_USAGE_TOPICS = ['reads', 'sources', 'continuations', 'authority'] as const
const RESEARCH_READ_SELECTION_MODES = [
  'discover', 'discover_batch', 'source_read', 'discovery_status',
  'read', 'search', 'history_inventory', 'history_search', 'history_read', 'history_traverse',
  'selected_context', 'canonical_items', 'compare', 'contributions',
] as const
const CANDIDATE_A1_REVIEW_MODES = ['usage', 'retrieve', 'submit'] as const
const CANDIDATE_A1_REVIEW_DISPOSITIONS = ['invalidated', 'admission_ready'] as const
const ADMISSION_GRANT_ROLES = ['reviewer', 'admitter'] as const
const ADMISSION_REVIEW_DISPOSITIONS = ['no_material_objection', 'material_objection'] as const
const RELEASE_SHA = /^[0-9a-f]{40}$/
const MISSION_ID = /^[A-Za-z0-9][A-Za-z0-9._:-]*$/

/** A single private operator home. Native login and refresh belong to Codex. */
export function assertSelectedAccountAvailable(codexHome: string): void {
  const stat = fs.lstatSync(codexHome)
  if (!stat.isDirectory() || stat.uid !== process.geteuid?.() || (stat.mode & 0o077) !== 0 ||
      fs.realpathSync.native(codexHome) !== codexHome) {
    throw new Error('Use a dedicated owner-only, non-symlinked CODEX_HOME')
  }
}

function requiredPath(value: string | undefined, label: string): string {
  if (value === undefined) throw new Error(label + ' must be supplied by the operator')
  return requireAbsolutePath(value, label)
}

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
  /** Optional source/test override; production uses the bounded observation-store defaults. */
  observationLimits?: Partial<RhObservationStoreLimits>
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
  nativeExecutableSha256?: string
  nativeStartupRefusalQualified?: boolean
  modelCatalogPath: string
  /** Set by the immutable release reader; explicit fixture configs may omit it. */
  modelRuntimeProfile?: ModelRuntimeProfile
  missionScriptPath: string
  missionModelProjectionPath: string
  missionModelProjection: MissionModelProjection
  closeoutMissionModelProjection: MissionModelProjection
  researchReadRequestSchema: Record<string, unknown>
  candidateA1ReviewGrantInputSchema: Record<string, unknown>
  candidateA1ReviewRequestSchema: Record<string, unknown>
  admissionCaseInputSchema: Record<string, unknown>
  participantAdmissionCaseInputSchema: Record<string, unknown>
  admissionGrantInputSchema: Record<string, unknown>
  admissionRequestSchema: Record<string, unknown>
  projectId: string
  missionId: string
  pollIntervalMs: number
  permissionProfileId: string
  trustedMcpServerIds: readonly string[]
  trustedAppIds: readonly string[]
  expectedCliVersion: string
  expectedModelProvider: ModelProvider
  expectedModelRuntime?: ModelRuntime
  expectedModel: string
  reasoningEffort: string
  /** Explicit in profile v2/v3; fixtures and historical v1 use their root effort. */
  helperReasoningEffort?: string
  /** Antigravity ACP provider settings when running an Antigravity primary or paired peer. */
  agyCliPath?: string
  agyCliSha256?: string
  agyHome?: string
  agyAuthMode?: AgyAuthMode
  agyGeminiBaseUrl?: string
  agyGeminiApiKey?: string
  peerRuntimeProfile?: PeerRuntimeProfile
}


/** All standalone scientific instruction and tool sources live under the read-only release. */
export function researchLeanMounts(repoRoot: string, _optional = false): { readOnlyRoots: string[] } {
  return { readOnlyRoots: [repoRoot] }
}

/** The first Collatz charter. Each App Server has its own
 * async dispatcher. The worker shell, computation, tools and provider keep
 * their existing concurrency. Other or subsequent Missions do not opt in. */
export function researchFamilyRuntime({ missionId, projectId }: Pick<MissionHostConfig, 'missionId' | 'projectId'>) {
  return projectId === COLLATZ_PROJECT_ID && missionId === 'mission.collatz.autonomous.1'
    ? { instructions: 'host', eventThreads: 2 } as const
    : undefined
}

/** The release selects the shared, read-only tools for every native research family. */
export function researchGoalProcessConfig(config: MissionHostConfig): GoalProcessConfig {
  if (config.expectedModelProvider !== 'openai') {
    throw new Error('Codex GoalProcessConfig requires expectedModelProvider === "openai"')
  }
  return {
    permissionProfileId: config.permissionProfileId,
    expectedCliVersion: config.expectedCliVersion,
    nativeExecutableSha256: config.nativeExecutableSha256,
    ...(config.nativeStartupRefusalQualified ? { nativeStartupRefusalQualified: true } : {}),
    expectedModelProvider: 'openai',
    expectedModel: config.expectedModel,
    reasoningEffort: config.reasoningEffort,
    publicReasoningSummary: 'auto',
    organicHelperReasoningEffort: config.helperReasoningEffort,
    modelCatalogPath: config.modelCatalogPath,
    appServerCwd: config.runtimeDir,
    protectedRoot: config.codexHome,
    ...researchLeanMounts(config.repoRoot),
    runtimeProxyCertificates: true,
  }
}

/** Release input, not a claim that a model or runtime has been qualified. */
export interface ModelRuntimeProfile {
  schema_version:
    | 'workstation_control.rh_model_runtime_profile.v1'
    | 'workstation_control.rh_model_runtime_profile.v2'
    | 'workstation_control.rh_model_runtime_profile.v3'
  provider: ModelProvider
  runtime?: ModelRuntime
  model: string
  reasoning_effort: string
  helper_reasoning_effort?: string
  native_cli_version: string
  /** Present on OpenAI/Codex profiles; absent at runtime on Antigravity/ACP profiles. */
  catalog_relative_path: string
  /** Present on OpenAI/Codex profiles; absent at runtime on Antigravity/ACP profiles. */
  catalog_sha256: string
  agy_cli_relative_path?: string
  agy_cli_sha256?: string
  peer_runtime?: PeerRuntimeProfile
}

/** Direct overrides exist for focused tests; production paths come from the constrained dispatcher environment. */
export interface MissionHostPathOverrides {
  projectId?: string
  repoRoot?: string
  missionWorkspaceRoot?: string
  goalsRoot?: string
  runtimeDir?: string
  codexHome?: string
  lockPath?: string
  pythonPath?: string
  codexCliPath?: string
  agyCliPath?: string
  agyHome?: string
  agyAuthMode?: AgyAuthMode
  agyGeminiBaseUrl?: string
  agyGeminiApiKey?: string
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

function executableDigest(file: string): string {
  const descriptor = fs.openSync(file, fs.constants.O_RDONLY | fs.constants.O_NOFOLLOW)
  const hash = createHash('sha256')
  try {
    const buffer = Buffer.allocUnsafe(1024 * 1024)
    for (;;) {
      const n = fs.readSync(descriptor, buffer, 0, buffer.length, null)
      if (!n) return hash.digest('hex')
      hash.update(buffer.subarray(0, n))
    }
  } finally { fs.closeSync(descriptor) }
}

function validateReleaseCodexRuntime(repoRoot: string, codexCliPath: string, expectedCliVersion: string,
  expectedCatalogSha256: string, expectedCatalogRelativePath: string, requireManagedHelpers: boolean): string | undefined {
  const runtimeDirectory = path.dirname(codexCliPath)
  const receiptPath = path.join(runtimeDirectory, 'runtime-identity.json')
  requireRootOwnedImmutablePath(receiptPath, 'file', 'RH release-native Codex receipt')
  const receipt = readJsonFile(receiptPath, 'RH release-native Codex receipt')
  const binaryNames = ['codex', 'codex-code-mode-host']
  if (
    !isRecord(receipt) ||
    receipt.schema !== 'rh-native-codex-build.v1' ||
    receipt.status !== 'passed' ||
    receipt.build_passed !== true ||
    receipt.upstream_version !== expectedCliVersion ||
    receipt.version_output !== `codex-cli ${expectedCliVersion}` ||
    typeof receipt.source_ref !== 'string' || !RELEASE_SHA.test(receipt.source_ref) ||
    !Array.isArray(receipt.binary_names) || canonicalJson(receipt.binary_names) !== canonicalJson(binaryNames) ||
    !isRecord(receipt.binaries) ||
    !isRecord(receipt.regression) ||
    receipt.regression.passed !== 1 || receipt.regression.failed !== 0 || receipt.regression.ignored !== 0
  ) {
    throw new Error('RH release-native Codex receipt does not identify the completed pinned runtime')
  }
  const patchPath = path.join(repoRoot, ...NATIVE_CODEX_PATCH_RELATIVE_PATH.split('/'))
  requireRootOwnedImmutablePath(patchPath, 'file', 'RH release-native Codex patch')
  if (receipt.patch_sha256 !== createHash('sha256').update(fs.readFileSync(patchPath)).digest('hex')) {
    throw new Error('RH release-native Codex receipt differs from the release patch')
  }
  const managedRecipe = receipt.managed_regression_recipe
  const managedRegression = receipt.managed_regression
  if (
    receipt.managed_patch_id !== NATIVE_MANAGED_PATCH_ID ||
    receipt.managed_patch_file !== NATIVE_MANAGED_PATCH_NAME ||
    !isRecord(managedRecipe) ||
    managedRecipe.name !== NATIVE_MANAGED_REGRESSION_NAME ||
    managedRecipe.file !== NATIVE_MANAGED_REGRESSION_FILE ||
    managedRecipe.schema !== 'rh.managed_participant_control.v1' ||
    managedRecipe.cases !== NATIVE_MANAGED_REGRESSION_CASE_COUNT ||
    !Array.isArray(managedRecipe.case_names) ||
    canonicalJson(managedRecipe.case_names) !== canonicalJson(NATIVE_MANAGED_REGRESSION_CASES) ||
    !isRecord(managedRegression) ||
    managedRegression.name !== NATIVE_MANAGED_REGRESSION_NAME ||
    managedRegression.passed !== managedRecipe.cases ||
    managedRegression.failed !== 0 || managedRegression.ignored !== 0 ||
    typeof receipt.managed_regression_result_sha256 !== 'string' ||
    !/^[0-9a-f]{64}$/.test(receipt.managed_regression_result_sha256)
  ) {
    throw new Error('RH release-native Codex receipt lacks completed managed-participant control qualification')
  }
  // These small source identities bind the admitted native control extension and
  // its actual focused verifier. An older otherwise valid native product cannot
  // supply the participant fence/custody API merely by reporting the same CLI version.
  const managedPatchPath = path.join(path.dirname(patchPath), NATIVE_MANAGED_PATCH_NAME)
  const managedRegressionPath = path.join(path.dirname(patchPath), NATIVE_MANAGED_REGRESSION_FILE)
  requireRootOwnedImmutablePath(managedPatchPath, 'file', 'RH release-native managed-participant patch')
  requireRootOwnedImmutablePath(managedRegressionPath, 'file', 'RH release-native managed-participant verifier')
  if (
    receipt.managed_patch_sha256 !== createHash('sha256').update(fs.readFileSync(managedPatchPath)).digest('hex') ||
    receipt.managed_regression_file_sha256 !== createHash('sha256').update(fs.readFileSync(managedRegressionPath)).digest('hex')
  ) {
    throw new Error('RH release-native managed-participant qualification differs from the release sources')
  }
  const ultraRecipe = receipt.ultra_regression_recipe
  const ultraRegression = receipt.ultra_regression
  // The staging recipe/sealer owns the complete test inventory. Bind its
  // completed result and exact verifier bytes here, not another list of names
  // that can drift whenever the native checks gain coverage.
  if (
    receipt.ultra_patch_id !== NATIVE_ULTRA_PATCH_ID ||
    receipt.ultra_patch_file !== NATIVE_ULTRA_PATCH_NAME ||
    !isRecord(ultraRecipe) ||
    ultraRecipe.name !== NATIVE_ULTRA_REGRESSION_NAME ||
    ultraRecipe.file !== NATIVE_ULTRA_REGRESSION_FILE ||
    ultraRecipe.schema !== 'rh.ultra_effort.v1' ||
    ultraRecipe.policy !== NATIVE_ULTRA_EFFORT_POLICY ||
    ultraRecipe.catalog_file !== expectedCatalogRelativePath ||
    typeof ultraRecipe.cases !== 'number' || !Number.isSafeInteger(ultraRecipe.cases) || ultraRecipe.cases <= 0 ||
    !Array.isArray(ultraRecipe.case_names) ||
    ultraRecipe.case_names.length !== ultraRecipe.cases ||
    ultraRecipe.case_names.some((name: unknown) => typeof name !== 'string' || !name.trim()) ||
    new Set(ultraRecipe.case_names).size !== ultraRecipe.cases ||
    !isRecord(ultraRegression) ||
    ultraRegression.name !== NATIVE_ULTRA_REGRESSION_NAME ||
    ultraRegression.passed !== ultraRecipe.cases ||
    ultraRegression.failed !== 0 || ultraRegression.ignored !== 0 ||
    receipt.ultra_catalog_sha256 !== expectedCatalogSha256 ||
    typeof receipt.ultra_regression_result_sha256 !== 'string' ||
    !/^[0-9a-f]{64}$/.test(receipt.ultra_regression_result_sha256)
  ) {
    throw new Error('RH release-native Codex receipt lacks completed fail-closed Ultra qualification for this catalog')
  }
  const ultraPatchPath = path.join(path.dirname(patchPath), NATIVE_ULTRA_PATCH_NAME)
  const ultraRegressionPath = path.join(path.dirname(patchPath), NATIVE_ULTRA_REGRESSION_FILE)
  requireRootOwnedImmutablePath(ultraPatchPath, 'file', 'RH release-native Ultra patch')
  requireRootOwnedImmutablePath(ultraRegressionPath, 'file', 'RH release-native Ultra verifier')
  if (
    receipt.ultra_patch_sha256 !== createHash('sha256').update(fs.readFileSync(ultraPatchPath)).digest('hex') ||
    receipt.ultra_regression_file_sha256 !== createHash('sha256').update(fs.readFileSync(ultraRegressionPath)).digest('hex')
  ) {
    throw new Error('RH release-native Ultra qualification differs from the release sources')
  }
  // The managed Host needs family custody for organic helpers. The shared
  // model-profile reader also serves ordinary formal workers and does not make
  // this managed topology a prerequisite for their generic native Ultra lane.
  if (requireManagedHelpers) {
    if (
      receipt.runtime_policy_patch_id !== NATIVE_RUNTIME_POLICY_PATCH_ID ||
      receipt.runtime_policy_patch_file !== NATIVE_RUNTIME_POLICY_PATCH_NAME ||
      !isRecord(managedRecipe.runtime_policy_input) ||
      canonicalJson(managedRecipe.runtime_policy_input) !== canonicalJson(NATIVE_RUNTIME_POLICY_INPUT)
    ) {
      throw new Error('RH release-native Codex receipt lacks completed managed runtime-policy input qualification')
    }
    const runtimePolicyPatchPath = path.join(path.dirname(patchPath), NATIVE_RUNTIME_POLICY_PATCH_NAME)
    requireRootOwnedImmutablePath(runtimePolicyPatchPath, 'file', 'RH release-native runtime-policy input patch')
    if (receipt.runtime_policy_patch_sha256 !== createHash('sha256').update(fs.readFileSync(runtimePolicyPatchPath)).digest('hex')) {
      throw new Error('RH release-native runtime-policy input qualification differs from the release patch')
    }
    for (const [key, id, name] of NATIVE_ADMISSION_PATCHES) {
      const file = path.join(path.dirname(patchPath), name)
      const label = `RH release-native ${key} patch`
      requireRootOwnedImmutablePath(file, 'file', label)
      if (
        receipt[`${key}_patch_id`] !== id ||
        receipt[`${key}_patch_file`] !== name ||
        receipt[`${key}_patch_sha256`] !== createHash('sha256').update(fs.readFileSync(file)).digest('hex')
      ) {
        throw new Error(`${label} differs from the native build receipt`)
      }
    }
    const helperRecipe = receipt.helper_regression_recipe
    const helperRegression = receipt.helper_regression
    if (
      receipt.helper_patch_id !== NATIVE_HELPER_PATCH_ID ||
      receipt.helper_patch_file !== NATIVE_HELPER_PATCH_NAME ||
      !isRecord(helperRecipe) ||
      helperRecipe.name !== NATIVE_HELPER_REGRESSION_NAME ||
      helperRecipe.file !== NATIVE_HELPER_REGRESSION_FILE ||
      helperRecipe.schema !== 'workstation_control.native_helper_lifecycle_verification.v1' ||
      helperRecipe.policy !== NATIVE_HELPER_POLICY ||
      !Array.isArray(helperRecipe.reasoning_policies) ||
      canonicalJson(helperRecipe.reasoning_policies) !== canonicalJson(NATIVE_HELPER_REASONING_POLICIES) ||
      !isRecord(helperRecipe.cold_recovery) ||
      canonicalJson(helperRecipe.cold_recovery) !== canonicalJson(NATIVE_HELPER_COLD_RECOVERY) ||
      helperRecipe.catalog_file !== expectedCatalogRelativePath ||
      helperRecipe.cases !== NATIVE_HELPER_REGRESSION_CASES.length ||
      !Array.isArray(helperRecipe.case_names) ||
      canonicalJson(helperRecipe.case_names) !== canonicalJson(NATIVE_HELPER_REGRESSION_CASES) ||
      !isRecord(helperRegression) ||
      helperRegression.name !== NATIVE_HELPER_REGRESSION_NAME ||
      helperRegression.passed !== NATIVE_HELPER_REGRESSION_CASES.length ||
      helperRegression.failed !== 0 || helperRegression.ignored !== 0 ||
      receipt.helper_catalog_sha256 !== expectedCatalogSha256 ||
      typeof receipt.helper_regression_result_sha256 !== 'string' ||
      !/^[0-9a-f]{64}$/.test(receipt.helper_regression_result_sha256)
    ) {
      throw new Error('RH release-native Codex receipt lacks completed managed helper family qualification for this catalog')
    }
    const helperPatchPath = path.join(path.dirname(patchPath), NATIVE_HELPER_PATCH_NAME)
    const helperRegressionPath = path.join(path.dirname(patchPath), NATIVE_HELPER_REGRESSION_FILE)
    requireRootOwnedImmutablePath(helperPatchPath, 'file', 'RH release-native helper family patch')
    requireRootOwnedImmutablePath(helperRegressionPath, 'file', 'RH release-native helper family verifier')
    if (
      receipt.helper_patch_sha256 !== createHash('sha256').update(fs.readFileSync(helperPatchPath)).digest('hex') ||
      receipt.helper_regression_file_sha256 !== createHash('sha256').update(fs.readFileSync(helperRegressionPath)).digest('hex')
    ) {
      throw new Error('RH release-native helper family qualification differs from the release sources')
    }
  }

  // This operator installation verifies executable bytes directly as well as
  // matching the release source, native qualifications and catalog identities.
  let codexSha256: string | undefined
  for (const name of binaryNames) {
    const identity = receipt.binaries[name]
    const stat = requireRootOwnedImmutablePath(path.join(runtimeDirectory, name), 'file', `RH release-native ${name}`)
    if (
      !isRecord(identity) ||
      typeof identity.sha256 !== 'string' || !/^[0-9a-f]{64}$/.test(identity.sha256) ||
      !Number.isSafeInteger(identity.size_bytes) || Number(identity.size_bytes) <= 0 ||
      stat.size !== identity.size_bytes ||
      identity.sha256 !== executableDigest(path.join(runtimeDirectory, name)) ||
      (process.platform !== 'win32' && (stat.mode & 0o111) === 0)
    ) {
      throw new Error(`RH release-native ${name} differs from its immutable installed closure`)
    }
    if (name === 'codex') codexSha256 = identity.sha256
  }
  return codexSha256
}

function parseMissionModelProjection(
  value: unknown,
  requiredOperations: readonly string[],
  toolName: string,
  label: string,
  expectedStrategyContinuation: 'continue' | 'closeout' | null,
): MissionModelProjection {
  if (!isRecord(value)) {
    throw new Error(`${label} must be an object`)
  }
  const allowedOperations = value.allowed_operations
  const inputSchema = value.input_schema
  const usage = value.usage
  requireExactKeys(
    value,
    ['allowed_operations', 'input_schema', 'schema_version', 'semantic_request_schema_version', 'usage'],
    label,
  )
  if (
    value.schema_version !== MODEL_PROJECTION_SCHEMA_VERSION ||
    value.semantic_request_schema_version !== SEMANTIC_REQUEST_SCHEMA_VERSION ||
    !Array.isArray(allowedOperations) ||
    canonicalJson(allowedOperations) !== canonicalJson(requiredOperations) ||
    !isRecord(inputSchema) ||
    !isRecord(usage)
  ) {
    throw new Error(`${label} differs from the pinned owner contract`)
  }
  requireExactKeys(usage, ['index', 'operation_guides'], 'RH Mission model usage projection')
  const usageIndex = usage.index
  const operationGuides = usage.operation_guides
  if (!isRecord(usageIndex) || !isRecord(operationGuides)) {
    throw new Error('RH Mission model usage projection differs from the pinned owner contract')
  }
  requireExactKeys(operationGuides, requiredOperations, `${label} operation guides`)
  if (
    usageIndex.schema_version !== MODEL_USAGE_SCHEMA_VERSION ||
    usageIndex.tool !== toolName ||
    usageIndex.status !== 'ok' ||
    usageIndex.semantic_operation_count !== requiredOperations.length ||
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
    canonicalJson(properties.operation.enum) !== canonicalJson([MODEL_USAGE_OPERATION, ...requiredOperations]) ||
    properties.input.type !== 'object' ||
    canonicalJson(inputSchema.required) !== canonicalJson(['operation', 'input'])
  ) {
    throw new Error('RH Mission model front door differs from the compact command grammar')
  }
  for (const operation of requiredOperations) {
    const guide = operationGuides[operation]
    if (
      !isRecord(guide) ||
      guide.schema_version !== MODEL_USAGE_SCHEMA_VERSION ||
      guide.tool !== toolName ||
      guide.status !== 'ok' ||
      guide.operation !== operation ||
      !isRecord(guide.input_schema) ||
      !Array.isArray(guide.examples)
    ) {
      throw new Error(`RH Mission model guide for ${operation} differs from its owner projection`)
    }
  }
  if (expectedStrategyContinuation !== null) {
    const strategyGuide = operationGuides.record_strategy
    const strategyInput = isRecord(strategyGuide)
      ? strategyGuide.input_schema
      : null
    const strategyProperties = isRecord(strategyInput)
      ? strategyInput.properties
      : null
    const continuationSchema = isRecord(strategyProperties)
      ? strategyProperties.mission_continuation
      : null
    requireEnumSchema(
      continuationSchema,
      [expectedStrategyContinuation],
      `${label} Strategy continuation schema`,
    )
    const examples = isRecord(strategyGuide) ? strategyGuide.examples : null
    if (
      !Array.isArray(examples) ||
      examples.length === 0 ||
      examples.some((example) => {
        const call = isRecord(example) ? example.call : null
        const input = isRecord(call) ? call.input : null
        return !isRecord(call) || call.operation !== 'record_strategy' ||
          !isRecord(input) || input.mission_continuation !== expectedStrategyContinuation
      })
    ) {
      throw new Error(`${label} Strategy examples grant the wrong continuation authority`)
    }
  }
  return {
    inputSchema,
    semanticRequestSchemaVersion: SEMANTIC_REQUEST_SCHEMA_VERSION,
    usageIndex,
    operationGuides: operationGuides as Record<string, Record<string, unknown>>,
  }
}

function requireEnumSchema(
  value: unknown,
  expected: readonly string[],
  label: string,
): void {
  if (
    !isRecord(value) ||
    value.type !== 'string' ||
    canonicalJson(value.enum) !== canonicalJson(expected)
  ) {
    throw new Error(`${label} differs from the pinned owner contract`)
  }
}

function requireTextSchema(value: unknown, label: string): void {
  if (!isRecord(value) || value.type !== 'string' || value.minLength !== 1) {
    throw new Error(`${label} differs from the pinned owner contract`)
  }
}

function validateResearchReadRequestSchema(value: unknown): Record<string, unknown> {
  if (!isRecord(value)) {
    throw new Error('RH Mission research-read request schema must be an object')
  }
  requireExactKeys(value, ['oneOf'], 'RH Mission research-read request schema')
  if (!Array.isArray(value.oneOf) || value.oneOf.length !== RESEARCH_READ_MODES.length) {
    throw new Error('RH Mission research-read modes differ from the pinned owner contract')
  }
  const [usage, retrieve] = value.oneOf
  const usageProperties = requireClosedObjectSchema(
    usage, ['mode', 'topics'], ['mode'], 'research-read usage request',
  )
  const retrieveProperties = requireClosedObjectSchema(
    retrieve, ['mode', 'selection'], ['mode', 'selection'], 'research-read retrieval request',
  )
  if (
    !isRecord(usageProperties.mode) || canonicalJson(usageProperties.mode) !== '{"const":"usage"}' ||
    !isRecord(retrieveProperties.mode) || canonicalJson(retrieveProperties.mode) !== '{"const":"retrieve"}'
  ) {
    throw new Error('RH Mission research-read modes differ from the pinned owner contract')
  }
  requireEnumSchema(
    requireOwnerArraySchema(usageProperties.topics, 1, 'research-read usage topics'),
    RESEARCH_READ_USAGE_TOPICS,
    'research-read usage topics',
  )
  const selection = retrieveProperties.selection
  if (!isRecord(selection)) {
    throw new Error('research-read selection schema must be an object')
  }
  requireExactKeys(selection, ['oneOf'], 'research-read selection schema')
  if (!Array.isArray(selection.oneOf)) {
    throw new Error('research-read selection modes are absent')
  }
  const modes = selection.oneOf.map((branch) => {
    if (
      !isRecord(branch) || branch.type !== 'object' || branch.additionalProperties !== false ||
      !isRecord(branch.properties) || !isRecord(branch.properties.mode) ||
      !Array.isArray(branch.required) || !branch.required.includes('mode') ||
      typeof branch.properties.mode.const !== 'string'
    ) {
      throw new Error('research-read selection must retain closed owner-projected modes')
    }
    return branch.properties.mode.const
  })
  if (canonicalJson([...modes].sort()) !== canonicalJson([...RESEARCH_READ_SELECTION_MODES].sort())) {
    throw new Error('research-read selection modes differ from the pinned owner contract')
  }
  return value
}

function requireClosedObjectSchema(
  value: unknown,
  expectedProperties: readonly string[],
  expectedRequired: readonly string[],
  label: string,
): Record<string, unknown> {
  if (!isRecord(value)) {
    throw new Error(`${label} must be an object`)
  }
  requireExactKeys(
    value,
    ['additionalProperties', 'properties', 'required', 'type'],
    label,
  )
  if (
    value.type !== 'object' ||
    value.additionalProperties !== false ||
    !isRecord(value.properties) ||
    canonicalJson(value.required) !== canonicalJson(expectedRequired)
  ) {
    throw new Error(`${label} differs from the pinned owner contract`)
  }
  requireExactKeys(value.properties, expectedProperties, `${label} properties`)
  return value.properties
}

function requireRecordReferenceSchema(value: unknown, prefix: string, label: string): void {
  const properties = requireClosedObjectSchema(
    value,
    ['id', 'payload_sha256', 'revision'],
    ['id', 'revision', 'payload_sha256'],
    label,
  )
  const id = properties.id
  const revision = properties.revision
  const payloadSha256 = properties.payload_sha256
  if (
    !isRecord(id) ||
    id.type !== 'string' ||
    typeof id.pattern !== 'string' ||
    !id.pattern.startsWith(`^(?:${prefix}):`) ||
    !isRecord(revision) ||
    revision.type !== 'integer' ||
    revision.minimum !== 1 ||
    !isRecord(payloadSha256) ||
    payloadSha256.type !== 'string' ||
    payloadSha256.pattern !== '^[0-9a-f]{64}(?![\\s\\S])'
  ) {
    throw new Error(`${label} differs from the pinned owner contract`)
  }
}

function requireOwnerArraySchema(
  value: unknown,
  minimumItems: number,
  label: string,
): Record<string, unknown> {
  if (
    !isRecord(value) ||
    value.type !== 'array' ||
    value.minItems !== minimumItems ||
    value.uniqueItems !== true ||
    !isRecord(value.items)
  ) {
    throw new Error(`${label} differs from the pinned owner contract`)
  }
  return value.items
}

function validateCandidateA1ReviewGrantInputSchema(value: unknown): Record<string, unknown> {
  const properties = requireClosedObjectSchema(
    value,
    ['assignment', 'candidate_ref', 'child_thread_id', 'context'],
    ['child_thread_id', 'assignment', 'context', 'candidate_ref'],
    'RH Mission Candidate A1 review grant input schema',
  )
  requireTextSchema(properties.child_thread_id, 'RH Mission Candidate A1 review child_thread_id schema')
  requireTextSchema(properties.assignment, 'RH Mission Candidate A1 review assignment schema')
  const contextProperties = requireClosedObjectSchema(
    properties.context,
    ['id', 'revision'],
    ['id', 'revision'],
    'RH Mission Candidate A1 review Context schema',
  )
  const contextId = contextProperties.id
  const contextRevision = contextProperties.revision
  if (
    !isRecord(contextId) ||
    contextId.type !== 'string' ||
    typeof contextId.pattern !== 'string' ||
    !contextId.pattern.startsWith('^(?:context):') ||
    !isRecord(contextRevision) ||
    contextRevision.type !== 'integer' ||
    contextRevision.minimum !== 1
  ) {
    throw new Error('RH Mission Candidate A1 review Context schema differs from the pinned owner contract')
  }
  requireRecordReferenceSchema(
    properties.candidate_ref,
    'candidate',
    'RH Mission Candidate A1 review Candidate reference schema',
  )
  return value as Record<string, unknown>
}

function validateCandidateA1ReviewRequestSchema(value: unknown): Record<string, unknown> {
  if (!isRecord(value)) {
    throw new Error('RH Mission Candidate A1 review request schema must be an object')
  }
  requireExactKeys(value, ['oneOf'], 'RH Mission Candidate A1 review request schema')
  const branches = value.oneOf
  if (!Array.isArray(branches) || branches.length !== CANDIDATE_A1_REVIEW_MODES.length) {
    throw new Error('RH Mission Candidate A1 review request schema differs from the pinned owner contract')
  }

  const byMode = new Map<string, Record<string, unknown>>()
  for (const branch of branches) {
    if (!isRecord(branch) || !isRecord(branch.properties) || !isRecord(branch.properties.mode)) {
      throw new Error('RH Mission Candidate A1 review request branch differs from the pinned owner contract')
    }
    const mode = branch.properties.mode.const
    if (typeof mode !== 'string' || byMode.has(mode)) {
      throw new Error('RH Mission Candidate A1 review request modes differ from the pinned owner contract')
    }
    byMode.set(mode, branch)
  }
  if (canonicalJson([...byMode.keys()]) !== canonicalJson(CANDIDATE_A1_REVIEW_MODES)) {
    throw new Error('RH Mission Candidate A1 review request modes differ from the pinned owner contract')
  }

  const usageProperties = requireClosedObjectSchema(
    byMode.get('usage'),
    ['mode'],
    ['mode'],
    'RH Mission Candidate A1 review usage request',
  )
  if (!isRecord(usageProperties.mode) || canonicalJson(usageProperties.mode) !== '{"const":"usage"}') {
    throw new Error('RH Mission Candidate A1 review usage request differs from the pinned owner contract')
  }

  const retrieveProperties = requireClosedObjectSchema(
    byMode.get('retrieve'),
    ['cursor', 'mode', 'page_size'],
    ['mode'],
    'RH Mission Candidate A1 review retrieve request',
  )
  const retrieveMode = retrieveProperties.mode
  const pageSize = retrieveProperties.page_size
  if (
    !isRecord(retrieveMode) ||
    retrieveMode.const !== 'retrieve' ||
    !isRecord(pageSize) ||
    pageSize.type !== 'integer' ||
    pageSize.minimum !== 1 ||
    pageSize.maximum !== 50
  ) {
    throw new Error('RH Mission Candidate A1 review retrieve request differs from the pinned owner contract')
  }
  requireTextSchema(retrieveProperties.cursor, 'RH Mission Candidate A1 review cursor schema')

  const submitProperties = requireClosedObjectSchema(
    byMode.get('submit'),
    [
      'cited_basis',
      'concrete_defects',
      'disposition',
      'limitations',
      'mode',
      'no_remaining_material_objection',
      'non_inferences',
      'review_finding',
    ],
    ['mode', 'disposition', 'review_finding', 'no_remaining_material_objection'],
    'RH Mission Candidate A1 review submit request',
  )
  if (
    !isRecord(submitProperties.mode) ||
    submitProperties.mode.const !== 'submit' ||
    !isRecord(submitProperties.no_remaining_material_objection) ||
    submitProperties.no_remaining_material_objection.type !== 'boolean'
  ) {
    throw new Error('RH Mission Candidate A1 review submit request differs from the pinned owner contract')
  }
  requireEnumSchema(
    submitProperties.disposition,
    CANDIDATE_A1_REVIEW_DISPOSITIONS,
    'RH Mission Candidate A1 review disposition schema',
  )
  requireTextSchema(submitProperties.review_finding, 'RH Mission Candidate A1 review finding schema')
  requireRecordReferenceSchema(
    requireOwnerArraySchema(submitProperties.cited_basis, 0, 'RH Mission Candidate A1 cited basis schema'),
    'evidence',
    'RH Mission Candidate A1 cited basis reference schema',
  )
  const defectProperties = requireClosedObjectSchema(
    requireOwnerArraySchema(
      submitProperties.concrete_defects,
      0,
      'RH Mission Candidate A1 concrete defects schema',
    ),
    ['affected_scope', 'exact_defect', 'sufficiency_basis'],
    ['exact_defect', 'affected_scope', 'sufficiency_basis'],
    'RH Mission Candidate A1 concrete defect schema',
  )
  requireTextSchema(defectProperties.exact_defect, 'RH Mission Candidate A1 exact defect schema')
  requireTextSchema(defectProperties.affected_scope, 'RH Mission Candidate A1 affected scope schema')
  requireTextSchema(defectProperties.sufficiency_basis, 'RH Mission Candidate A1 sufficiency basis schema')
  for (const key of ['limitations', 'non_inferences'] as const) {
    const item = requireOwnerArraySchema(
      submitProperties[key],
      0,
      `RH Mission Candidate A1 ${key} schema`,
    )
    requireTextSchema(item, `RH Mission Candidate A1 ${key} item schema`)
  }
  return value
}

function requireContextSelectorSchema(value: unknown, label: string): void {
  const properties = requireClosedObjectSchema(
    value,
    ['id', 'revision'],
    ['id', 'revision'],
    label,
  )
  const id = properties.id
  const revision = properties.revision
  if (
    !isRecord(id) ||
    id.type !== 'string' ||
    typeof id.pattern !== 'string' ||
    !id.pattern.startsWith('^(?:context):') ||
    !isRecord(revision) ||
    revision.type !== 'integer' ||
    revision.minimum !== 1
  ) {
    throw new Error(`${label} differs from the pinned owner contract`)
  }
}

function validateAdmissionCaseInputSchema(value: unknown): Record<string, unknown> {
  const properties = requireClosedObjectSchema(
    value,
    ['candidate_ref'],
    ['candidate_ref'],
    'RH Mission Admission Case input schema',
  )
  requireRecordReferenceSchema(
    properties.candidate_ref,
    'candidate',
    'RH Mission Admission Case Candidate reference schema',
  )
  return value as Record<string, unknown>
}

function validateParticipantAdmissionCaseInputSchema(value: unknown): Record<string, unknown> {
  const label = 'RH Mission participant Admission Case input schema'
  if (!isRecord(value) || !Array.isArray(value.oneOf) || value.oneOf.length !== 2) {
    throw new Error(`${label} differs from the pinned owner contract`)
  }
  requireExactKeys(value, ['oneOf'], label)
  const [open, escalate] = value.oneOf
  const escalationFields = ['case_ref', 'second_judgment_reason']
  const request = requireClosedObjectSchema(escalate, escalationFields, escalationFields, `${label} second judgment`)
  requireRecordReferenceSchema(request.case_ref, 'evidence', `${label} open Case reference`)
  requireTextSchema(request.second_judgment_reason, `${label} second judgment reason`)
  const props = requireClosedObjectSchema(open, ['candidate_ref', 'intermediate'], ['candidate_ref'], label)
  requireRecordReferenceSchema(props.candidate_ref, 'candidate', `${label} Candidate reference`)
  const fields = ['claim_id', 'expected_head', 'dependencies', 'change_basis']
  // Validate the request shape separately from its participant-facing guidance.
  const intermediate = isRecord(props.intermediate) ? { ...props.intermediate } : props.intermediate
  if (isRecord(intermediate) && typeof intermediate.description === 'string') delete intermediate.description
  const claim = requireClosedObjectSchema(intermediate, [...fields, 'second_judgment_reason'], fields, `${label} intermediate claim`)
  const claimId = { type: 'string', pattern: String.raw`^claim\.[A-Za-z0-9_.:-]{1,154}(?![\s\S])` }
  requireTextSchema(claim.change_basis, `${label} change basis`)
  requireTextSchema(claim.second_judgment_reason, `${label} intermediate second judgment reason`)
  const ref = requireOwnerArraySchema(claim.dependencies, 0, `${label} dependencies`)
  const refFields = ['family', 'identity', 'revision', 'payload_sha256']
  const properties = requireClosedObjectSchema(ref, refFields, refFields, `${label} dependency`)
  if (
    canonicalJson(claim.claim_id) !== canonicalJson(claimId) || canonicalJson(properties.identity) !== canonicalJson(claimId) ||
    !isRecord(properties.family) || properties.family.const !== 'claims' ||
    !isRecord(properties.revision) || properties.revision.type !== 'integer' || properties.revision.minimum !== 0 ||
    !isRecord(properties.payload_sha256) || properties.payload_sha256.type !== 'string' ||
    properties.payload_sha256.pattern !== '^[0-9a-f]{64}(?![\\s\\S])' ||
    canonicalJson(claim.expected_head) !== canonicalJson({ oneOf: [ref, { type: 'null' }] })
  ) {
    throw new Error(`${label} reference differs from the pinned owner contract`)
  }
  return value as Record<string, unknown>
}

function validateAdmissionGrantInputSchema(value: unknown): Record<string, unknown> {
  const properties = requireClosedObjectSchema(
    value,
    ['assignment', 'case_ref', 'child_thread_id', 'context', 'role'],
    ['role', 'child_thread_id', 'assignment', 'context', 'case_ref'],
    'RH Mission Admission grant input schema',
  )
  requireEnumSchema(properties.role, ADMISSION_GRANT_ROLES, 'RH Mission Admission grant role schema')
  requireTextSchema(properties.child_thread_id, 'RH Mission Admission child_thread_id schema')
  requireTextSchema(properties.assignment, 'RH Mission Admission assignment schema')
  requireContextSelectorSchema(properties.context, 'RH Mission Admission Context schema')
  requireRecordReferenceSchema(
    properties.case_ref,
    'evidence',
    'RH Mission Admission Case reference schema',
  )
  return value as Record<string, unknown>
}

function requireTextArraySchema(value: unknown, label: string): void {
  const item = requireOwnerArraySchema(value, 0, label)
  requireTextSchema(item, `${label} item`)
}

function requireAdmissionCitedBasis(value: unknown, minimumItems: number, label: string): void {
  const citedBasis = requireClosedObjectSchema(
    requireOwnerArraySchema(value, minimumItems, label),
    ['identity', 'kind', 'payload_sha256', 'revision'],
    ['kind', 'identity', 'revision', 'payload_sha256'],
    `${label} reference schema`,
  )
  requireEnumSchema(citedBasis.kind, ['evidence', 'context', 'branch', 'candidate'], `${label} kind schema`)
  requireTextSchema(citedBasis.identity, `${label} identity schema`)
  if (
    !isRecord(citedBasis.revision) || citedBasis.revision.type !== 'integer' || citedBasis.revision.minimum !== 1 ||
    !isRecord(citedBasis.payload_sha256) || citedBasis.payload_sha256.type !== 'string' ||
    citedBasis.payload_sha256.pattern !== '^[0-9a-f]{64}(?![\\s\\S])'
  ) {
    throw new Error(`${label} reference schema differs from the pinned owner contract`)
  }
}

function validateAdmissionRequestSchema(value: unknown): Record<string, unknown> {
  if (!isRecord(value)) {
    throw new Error('RH Mission Admission request schema must be an object')
  }
  requireExactKeys(value, ['oneOf'], 'RH Mission Admission request schema')
  const branches = value.oneOf
  if (!Array.isArray(branches) || branches.length !== 5) {
    throw new Error('RH Mission Admission request schema differs from the pinned owner contract')
  }
  const usageProperties = requireClosedObjectSchema(
    branches[0], ['mode'], ['mode'], 'RH Mission Admission usage request',
  )
  if (!isRecord(usageProperties.mode) || usageProperties.mode.const !== 'usage') {
    throw new Error('RH Mission Admission usage request differs from the pinned owner contract')
  }
  const retrieveProperties = requireClosedObjectSchema(
    branches[1],
    ['cursor', 'mode', 'page_size'],
    ['mode'],
    'RH Mission Admission retrieve request',
  )
  if (
    !isRecord(retrieveProperties.mode) ||
    retrieveProperties.mode.const !== 'retrieve' ||
    !isRecord(retrieveProperties.page_size) ||
    retrieveProperties.page_size.type !== 'integer' ||
    retrieveProperties.page_size.minimum !== 1 ||
    retrieveProperties.page_size.maximum !== 50
  ) {
    throw new Error('RH Mission Admission retrieve request differs from the pinned owner contract')
  }
  requireTextSchema(retrieveProperties.cursor, 'RH Mission Admission cursor schema')

  const reviewProperties = requireClosedObjectSchema(
    branches[2],
    ['cited_basis', 'disposition', 'limitations', 'mode', 'non_inferences', 'objection_resolutions', 'objections', 'reconstruction', 'review_finding', 'second_judgment_reason'],
    ['mode', 'disposition', 'review_finding'],
    'RH Mission Admission Review submit request',
  )
  if (!isRecord(reviewProperties.mode) || reviewProperties.mode.const !== 'submit') {
    throw new Error('RH Mission Admission Review submit request differs from the pinned owner contract')
  }
  requireEnumSchema(
    reviewProperties.disposition,
    ADMISSION_REVIEW_DISPOSITIONS,
    'RH Mission Admission Review disposition schema',
  )
  requireTextSchema(reviewProperties.review_finding, 'RH Mission Admission Review finding schema')
  requireTextSchema(reviewProperties.second_judgment_reason, 'RH Mission intermediate Review second judgment reason schema')
  const reconstructionFields = ['hypotheses', 'derivation', 'conclusion'] as const
  const reconstruction = requireClosedObjectSchema(
    reviewProperties.reconstruction, reconstructionFields, reconstructionFields, 'RH Mission Admission reconstruction schema',
  )
  for (const field of reconstructionFields) {
    requireTextSchema(reconstruction[field], `RH Mission Admission reconstruction ${field} schema`)
  }
  const objectionProperties = requireClosedObjectSchema(
    requireOwnerArraySchema(reviewProperties.objections, 0, 'RH Mission Admission objections schema'),
    ['affected_scope', 'exact_objection', 'materiality_basis'],
    ['exact_objection', 'affected_scope', 'materiality_basis'],
    'RH Mission Admission objection schema',
  )
  for (const key of ['affected_scope', 'exact_objection', 'materiality_basis'] as const) {
    requireTextSchema(objectionProperties[key], `RH Mission Admission objection ${key} schema`)
  }
  requireAdmissionCitedBasis(reviewProperties.cited_basis, 0, 'RH Mission Admission cited basis')
  const resolution = requireClosedObjectSchema(
    requireOwnerArraySchema(reviewProperties.objection_resolutions, 1, 'RH Mission Admission objection resolutions schema'),
    ['cited_basis', 'objection_index', 'resolution'],
    ['objection_index', 'resolution', 'cited_basis'],
    'RH Mission Admission objection resolution schema',
  )
  if (!isRecord(resolution.objection_index) || resolution.objection_index.type !== 'integer' || resolution.objection_index.minimum !== 0) {
    throw new Error('RH Mission Admission objection resolution index differs from the pinned owner contract')
  }
  requireTextSchema(resolution.resolution, 'RH Mission Admission objection resolution text schema')
  requireAdmissionCitedBasis(resolution.cited_basis, 1, 'RH Mission Admission objection resolution cited basis')
  requireTextArraySchema(reviewProperties.limitations, 'RH Mission Admission Review limitations schema')
  requireTextArraySchema(reviewProperties.non_inferences, 'RH Mission Admission Review non-inferences schema')

  const authorizeProperties = requireClosedObjectSchema(
    branches[3],
    ['decision_basis', 'disposition', 'limitations', 'mode', 'non_inferences', 'verified_reconstruction'],
    ['mode', 'disposition', 'decision_basis'],
    'RH Mission Admission authorize submit request',
  )
  if (
    !isRecord(authorizeProperties.mode) || authorizeProperties.mode.const !== 'submit' ||
    !isRecord(authorizeProperties.disposition) ||
    authorizeProperties.disposition.const !== 'authorize_exact_delta'
  ) {
    throw new Error('RH Mission Admission authorize submit request differs from the pinned owner contract')
  }
  requireTextSchema(authorizeProperties.decision_basis, 'RH Mission Admission authorize basis schema')
  const reconstructionDigest = authorizeProperties.verified_reconstruction
  if (!isRecord(reconstructionDigest) || reconstructionDigest.type !== 'string' ||
      reconstructionDigest.pattern !== '^[0-9a-f]{64}(?![\\s\\S])') {
    throw new Error('RH Mission Admission verified reconstruction digest differs from the pinned owner contract')
  }
  requireTextArraySchema(authorizeProperties.limitations, 'RH Mission Admission authorize limitations schema')
  requireTextArraySchema(authorizeProperties.non_inferences, 'RH Mission Admission authorize non-inferences schema')

  const rejectProperties = requireClosedObjectSchema(
    branches[4],
    ['cited_basis', 'decision_basis', 'disposition', 'limitations', 'mode', 'non_inferences', 'objections'],
    ['mode', 'disposition', 'decision_basis', 'objections', 'cited_basis'],
    'RH Mission Admission reject submit request',
  )
  if (
    !isRecord(rejectProperties.mode) || rejectProperties.mode.const !== 'submit' ||
    !isRecord(rejectProperties.disposition) || rejectProperties.disposition.const !== 'reject'
  ) {
    throw new Error('RH Mission Admission reject submit request differs from the pinned owner contract')
  }
  requireTextSchema(rejectProperties.decision_basis, 'RH Mission Admission reject basis schema')
  const rejectObjectionProperties = requireClosedObjectSchema(
    requireOwnerArraySchema(rejectProperties.objections, 1, 'RH Mission Admission reject objections schema'),
    ['affected_scope', 'exact_objection', 'materiality_basis'],
    ['exact_objection', 'affected_scope', 'materiality_basis'],
    'RH Mission Admission reject objection schema',
  )
  for (const key of ['affected_scope', 'exact_objection', 'materiality_basis'] as const) {
    requireTextSchema(rejectObjectionProperties[key], `RH Mission Admission reject objection ${key} schema`)
  }
  requireAdmissionCitedBasis(rejectProperties.cited_basis, 1, 'RH Mission Admission reject cited basis')
  requireTextArraySchema(rejectProperties.limitations, 'RH Mission Admission reject limitations schema')
  requireTextArraySchema(rejectProperties.non_inferences, 'RH Mission Admission reject non-inferences schema')
  return value
}

function loadMissionModelProjection(projectionPath: string): Readonly<{
  root: MissionModelProjection
  closeoutRoot: MissionModelProjection
  researchReadRequestSchema: Record<string, unknown>
  candidateA1ReviewGrantInputSchema: Record<string, unknown>
  candidateA1ReviewRequestSchema: Record<string, unknown>
  admissionCaseInputSchema: Record<string, unknown>
  participantAdmissionCaseInputSchema: Record<string, unknown>
  admissionGrantInputSchema: Record<string, unknown>
  admissionRequestSchema: Record<string, unknown>
}> {
  requireRootOwnedImmutablePath(projectionPath, 'file', 'RH Mission model projection')
  const value = readJsonFile(projectionPath, 'RH Mission model projection')
  if (!isRecord(value)) {
    throw new Error('RH Mission model projection must be an object')
  }
  requireExactKeys(
    value,
    [
      'admission_tool',
      'candidate_a1_review_tool',
      'closeout_root_tool',
      'research_read_tool',
      'root_tool',
      'schema_version',
    ],
    'RH Mission Host model projection',
  )
  const rootTool = value.root_tool
  const closeoutRootTool = value.closeout_root_tool
  const researchReadTool = value.research_read_tool
  const candidateA1ReviewTool = value.candidate_a1_review_tool
  const admissionTool = value.admission_tool
  if (
    value.schema_version !== HOST_MODEL_PROJECTION_SCHEMA_VERSION ||
    !isRecord(rootTool) ||
    !isRecord(closeoutRootTool) ||
    !isRecord(researchReadTool) ||
    !isRecord(candidateA1ReviewTool) ||
    !isRecord(admissionTool)
  ) {
    throw new Error('RH Mission Host model projection differs from the pinned owner contract')
  }
  requireExactKeys(rootTool, ['model_projection', 'name'], 'RH Mission root-tool projection')
  requireExactKeys(
    closeoutRootTool,
    ['model_projection', 'name'],
    'RH Mission closeout-root-tool projection',
  )
  requireExactKeys(
    candidateA1ReviewTool,
    ['grant_input_schema', 'grant_tool_name', 'name', 'page_tool_name', 'request_schema'],
    'RH Mission Candidate A1 review-tool projection',
  )
  requireExactKeys(
    researchReadTool,
    ['name', 'page_tool_name', 'request_schema'],
    'RH Mission research-read-tool projection',
  )
  requireExactKeys(
    admissionTool,
    [
      'case_input_schema',
      'participant_case_input_schema',
      'grant_input_schema',
      'grant_tool_name',
      'name',
      'open_tool_name',
      'page_tool_name',
      'request_schema',
    ],
    'RH Mission Admission-tool projection',
  )
  if (
    rootTool.name !== 'rh_mission' ||
    closeoutRootTool.name !== 'rh_mission' ||
    researchReadTool.name !== 'rh_mission_research_read' ||
    researchReadTool.page_tool_name !== 'rh_mission_research_read_page' ||
    candidateA1ReviewTool.name !== 'rh_mission_a1_review' ||
    candidateA1ReviewTool.grant_tool_name !== 'rh_mission_a1_review_grant' ||
    candidateA1ReviewTool.page_tool_name !== 'rh_mission_a1_review_page' ||
    admissionTool.name !== 'rh_mission_admission' ||
    admissionTool.open_tool_name !== 'rh_mission_admission_open' ||
    admissionTool.grant_tool_name !== 'rh_mission_admission_grant' ||
    admissionTool.page_tool_name !== 'rh_mission_admission_page'
  ) {
    throw new Error('RH Mission Host tool names differ from the pinned owner contract')
  }
  return {
    root: parseMissionModelProjection(
      rootTool.model_projection,
      REQUIRED_OPERATIONS,
      'rh_mission',
      'RH Mission root model projection',
      'continue',
    ),
    closeoutRoot: parseMissionModelProjection(
      closeoutRootTool.model_projection,
      CLOSEOUT_OPERATIONS,
      'rh_mission',
      'RH Mission closeout root model projection',
      'closeout',
    ),
    researchReadRequestSchema: validateResearchReadRequestSchema(researchReadTool.request_schema),
    candidateA1ReviewGrantInputSchema: validateCandidateA1ReviewGrantInputSchema(
      candidateA1ReviewTool.grant_input_schema,
    ),
    candidateA1ReviewRequestSchema: validateCandidateA1ReviewRequestSchema(
      candidateA1ReviewTool.request_schema,
    ),
    admissionCaseInputSchema: validateAdmissionCaseInputSchema(
      admissionTool.case_input_schema,
    ),
    participantAdmissionCaseInputSchema: validateParticipantAdmissionCaseInputSchema(
      admissionTool.participant_case_input_schema,
    ),
    admissionGrantInputSchema: validateAdmissionGrantInputSchema(
      admissionTool.grant_input_schema,
    ),
    admissionRequestSchema: validateAdmissionRequestSchema(
      admissionTool.request_schema,
    ),
  }
}

export interface PinnedLaunchContextPolicy {
  catalogPath: string
  catalogSha256: string
  contextWindowTokens: number
  effectiveContextWindowPercent: number
  effectiveContextAllowanceTokens: number
  baseInstructions: string
  baseInstructionsSource: 'model_messages.instructions_template'
  rootBackendEffort: string
  helperBackendEffort: string
  configuredCompactionThresholdTokens: number | null
}

export function loadPinnedCodexModelCatalog(catalogPath: string, selection: Pick<ModelRuntimeProfile,
  'model' | 'reasoning_effort' | 'native_cli_version'> & Partial<Pick<ModelRuntimeProfile, 'catalog_sha256' | 'helper_reasoning_effort'>> = {
    model: PINNED_MODEL, reasoning_effort: PINNED_REASONING_EFFORT, native_cli_version: PINNED_CODEX_CLI_VERSION,
  }): PinnedLaunchContextPolicy {
  requireRootOwnedImmutablePath(catalogPath, 'file', 'pinned Codex model catalog')
  if (fs.realpathSync.native(catalogPath) !== catalogPath) throw new Error('pinned Codex model catalog is redirected')
  const catalogBytes = fs.readFileSync(catalogPath)
  let value: unknown
  try { value = JSON.parse(catalogBytes.toString('utf8')) } catch { throw new Error('pinned Codex model catalog is not one JSON document') }
  if (!isRecord(value)) {
    throw new Error('pinned Codex model catalog must be one object')
  }
  requireExactKeys(value, ['models'], 'pinned Codex model catalog')
  const models = value.models
  if (!Array.isArray(models) || models.length !== 1 || !isRecord(models[0])) {
    throw new Error('pinned Codex model catalog must contain exactly one complete model record')
  }
  const minimumClientVersion = models[0].minimal_client_version
  const minimumVersionParts = typeof minimumClientVersion === 'string'
    ? /^(0|[1-9]\d*)\.(0|[1-9]\d*)\.(0|[1-9]\d*)$/.exec(minimumClientVersion)?.slice(1).map(Number)
    : undefined
  // Some authentic catalogs omit this field. Absence does not establish native
  // compatibility: the exact installed product must still have completed its
  // qualification. Never invent a minimum version in the source record.
  if (minimumClientVersion !== undefined && (!minimumVersionParts || !minimumVersionParts.every(Number.isSafeInteger))) {
    throw new Error('pinned Codex model catalog must declare a valid minimal_client_version')
  }
  const pinnedVersionParts = selection.native_cli_version.split('.').map(Number)
  const differingPart = minimumVersionParts?.findIndex((part, index) => part !== pinnedVersionParts[index]) ?? -1
  if (differingPart !== -1 && minimumVersionParts![differingPart]! > pinnedVersionParts[differingPart]!) {
    throw new Error('pinned Codex version is below the model catalog minimal_client_version')
  }
  const model = models[0]
  const supported = model.supported_reasoning_levels
  const helperEffort = selection.helper_reasoning_effort ?? selection.reasoning_effort
  if (
    model.slug !== selection.model ||
    !SELECTABLE_REASONING_EFFORTS.includes(selection.reasoning_effort as typeof SELECTABLE_REASONING_EFFORTS[number]) ||
    !SELECTABLE_REASONING_EFFORTS.includes(helperEffort as typeof SELECTABLE_REASONING_EFFORTS[number]) ||
    !['v1', 'v2'].includes(String(model.multi_agent_version)) ||
    !Array.isArray(supported) ||
    supported.length === 0 ||
    supported.some(level => !isRecord(level) || typeof level.effort !== 'string' || typeof level.description !== 'string') ||
    !supported.some(level => isRecord(level) && level.effort === selection.reasoning_effort) ||
    !supported.some(level => isRecord(level) && level.effort === helperEffort) ||
    !supported.some(level => isRecord(level) && level.effort === model.default_reasoning_level)
  ) {
    throw new Error('pinned Codex model catalog differs from the exact selected model/effort policy')
  }
  const backendEffort = model.multi_agent_reasoning_effort
  if ((selection.reasoning_effort === 'ultra' || helperEffort === 'ultra') &&
      (typeof backendEffort !== 'string' || !['low', 'medium', 'high', 'xhigh', 'max'].includes(backendEffort)
      || !supported.some(level => isRecord(level) && level.effort === backendEffort))) {
    throw new Error('pinned Codex Ultra requires an explicit supported backend reasoning effort; fallback is forbidden')
  }
  const messages = model.model_messages
  // Authentic upstream codex-rs/models-manager/models.json omits
  // effective_context_window_percent (Rust ModelInfo defaults it to 95) and
  // explicitly serializes optional auto_compact_token_limit /
  // instructions_variables as null. Explicit invalid values still fail closed.
  const effectiveContextWindowPercent = model.effective_context_window_percent === undefined
    ? 95
    : model.effective_context_window_percent
  if (
    !Number.isSafeInteger(model.context_window) || (model.context_window as number) <= 0 ||
    !Number.isSafeInteger(effectiveContextWindowPercent) ||
    (effectiveContextWindowPercent as number) <= 0 ||
    (effectiveContextWindowPercent as number) > 100 ||
    !isRecord(messages) || typeof messages.instructions_template !== 'string' || messages.instructions_template.length === 0 ||
    (model.base_instructions !== undefined && messages.instructions_template !== model.base_instructions) ||
    (messages.instructions_variables !== undefined && messages.instructions_variables !== null &&
      (!isRecord(messages.instructions_variables) ||
        Object.values(messages.instructions_variables).some((value) => value !== ''))) ||
    (model.auto_compact_token_limit !== undefined && model.auto_compact_token_limit !== null &&
      (!Number.isSafeInteger(model.auto_compact_token_limit) || (model.auto_compact_token_limit as number) <= 0))
  ) {
    throw new Error('pinned Codex launch context accounting is not established')
  }
  const catalogSha256 = createHash('sha256').update(catalogBytes).digest('hex')
  if (selection.catalog_sha256 !== undefined && catalogSha256 !== selection.catalog_sha256) {
    throw new Error('pinned Codex model catalog differs from the immutable profile digest')
  }
  return {
    catalogPath,
    catalogSha256,
    contextWindowTokens: model.context_window as number,
    effectiveContextWindowPercent: effectiveContextWindowPercent as number,
    effectiveContextAllowanceTokens: Math.floor(
      (model.context_window as number) * (effectiveContextWindowPercent as number) / 100,
    ),
    baseInstructions: messages.instructions_template,
    baseInstructionsSource: 'model_messages.instructions_template',
    rootBackendEffort: selection.reasoning_effort === 'ultra'
      ? backendEffort as string
      : selection.reasoning_effort === 'persistent'
        ? 'disabled'
        : selection.reasoning_effort,
    helperBackendEffort: helperEffort === 'ultra'
      ? backendEffort as string
      : helperEffort === 'persistent'
        ? 'disabled'
        : helperEffort,
    configuredCompactionThresholdTokens: typeof model.auto_compact_token_limit === 'number'
      ? model.auto_compact_token_limit
      : null,
  }
}

function isSafeReleaseRelativePath(value: unknown, prefix: string): value is string {
  return (
    typeof value === 'string' &&
    value.startsWith(prefix) &&
    !value.includes('\\') &&
    !value.split('/').some((part) => !part || part === '.' || part === '..' || !/^[A-Za-z0-9._-]+$/.test(part))
  )
}

function validatePeerRuntimeProfile(value: unknown): PeerRuntimeProfile {
  if (!isRecord(value)) {
    throw new Error('RH model runtime profile peer_runtime must be one object')
  }
  const provider = value.provider
  if (provider !== 'openai' && provider !== 'antigravity') {
    throw new Error('RH model runtime profile peer_runtime has an unsupported provider')
  }
  const expectedRuntime = SUPPORTED_MODEL_PROVIDER_RUNTIMES[provider]
  requireExactKeys(
    value,
    [
      'provider',
      'runtime',
      'model',
      'reasoning_effort',
      'native_cli_version',
      ...(provider === 'openai'
        ? ['catalog_relative_path', 'catalog_sha256']
        : ['agy_cli_relative_path', 'agy_cli_sha256']),
    ],
    'RH model runtime profile peer_runtime',
  )
  const identifier = /^[A-Za-z0-9][A-Za-z0-9._-]*$/
  const version =
    typeof value.native_cli_version === 'string'
      ? /^(0|[1-9]\d*)\.(0|[1-9]\d*)\.(0|[1-9]\d*)$/.exec(value.native_cli_version)?.slice(1).map(Number)
      : undefined
  if (
    value.runtime !== expectedRuntime ||
    typeof value.model !== 'string' ||
    !identifier.test(value.model) ||
    !SELECTABLE_REASONING_EFFORTS_V3.includes(
      value.reasoning_effort as (typeof SELECTABLE_REASONING_EFFORTS_V3)[number],
    ) ||
    !version ||
    !version.every(Number.isSafeInteger)
  ) {
    throw new Error('RH model runtime profile peer_runtime has an invalid model, runtime or version binding')
  }
  if (provider === 'openai') {
    if (
      typeof value.catalog_sha256 !== 'string' ||
      !/^[0-9a-f]{64}$/.test(value.catalog_sha256) ||
      !isSafeReleaseRelativePath(
        value.catalog_relative_path,
        'systems/workstation_control/services/rh-mission-host/assets/',
      )
    ) {
      throw new Error('RH model runtime profile peer_runtime has an invalid OpenAI catalog binding')
    }
  } else {
    if (
      typeof value.agy_cli_sha256 !== 'string' ||
      !/^[0-9a-f]{64}$/.test(value.agy_cli_sha256) ||
      !isSafeReleaseRelativePath(
        value.agy_cli_relative_path,
        'systems/workstation_control/services/rh-mission-host/runtime/',
      )
    ) {
      throw new Error('RH model runtime profile peer_runtime has an invalid Antigravity CLI binding')
    }
  }
  return value as unknown as PeerRuntimeProfile
}

function validateReleaseAntigravityRuntime(
  repoRoot: string,
  agyCliPath: string,
  expectedCliSha256: string,
): { cliSha256: string; receiptPath: string; receiptSha256: string } {
  requireRootOwnedImmutablePath(agyCliPath, 'file', 'Antigravity CLI')
  if (fs.realpathSync.native(agyCliPath) !== agyCliPath) {
    throw new Error('Antigravity CLI is redirected')
  }
  const cliSha256 = createHash('sha256').update(fs.readFileSync(agyCliPath)).digest('hex')
  if (cliSha256 !== expectedCliSha256) {
    throw new Error('Antigravity CLI digest differs from the immutable profile digest')
  }
  const siblingReceipt = path.join(path.dirname(agyCliPath), 'runtime-identity.json')
  const hostReceipt = path.join(repoRoot, 'systems/workstation_control/services/rh-mission-host/runtime/runtime-identity.json')
  const receiptPath = fs.existsSync(siblingReceipt) ? siblingReceipt : hostReceipt
  requireRootOwnedImmutablePath(receiptPath, 'file', 'Antigravity runtime receipt')
  if (fs.realpathSync.native(receiptPath) !== receiptPath) {
    throw new Error('Antigravity runtime receipt is redirected')
  }
  const receiptSha256 = createHash('sha256').update(fs.readFileSync(receiptPath)).digest('hex')
  return { cliSha256, receiptPath, receiptSha256 }
}

function readModelRuntimeProfile(repoRoot: string): { profile: ModelRuntimeProfile; profilePath: string; profileSha256: string } {
  const profilePaths = [
    MODEL_RUNTIME_PROFILE_V3_RELATIVE_PATH,
    MODEL_RUNTIME_PROFILE_RELATIVE_PATH,
    LEGACY_MODEL_RUNTIME_PROFILE_RELATIVE_PATH,
  ]
    .map(relative => path.join(repoRoot, relative)).filter(candidate => {
      try { fs.lstatSync(candidate); return true } catch (error) {
        if ((error as NodeJS.ErrnoException).code === 'ENOENT') return false
        throw error
      }
    })
  if (profilePaths.length !== 1) throw new Error('RH release must contain exactly one versioned model runtime profile')
  const profilePath = profilePaths[0]!
  requireRootOwnedImmutablePath(profilePath, 'file', 'RH model runtime profile')
  if (fs.realpathSync.native(profilePath) !== profilePath) throw new Error('RH model runtime profile is redirected')
  const bytes = fs.readFileSync(profilePath)
  let value: unknown
  try { value = JSON.parse(bytes.toString('utf8')) } catch { throw new Error('RH model runtime profile is not one JSON document') }
  if (!isRecord(value)) throw new Error('RH model runtime profile must be one object')
  const identifier = /^[A-Za-z0-9][A-Za-z0-9._-]*$/
  const version = typeof value.native_cli_version === 'string'
    ? /^(0|[1-9]\d*)\.(0|[1-9]\d*)\.(0|[1-9]\d*)$/.exec(value.native_cli_version)?.slice(1).map(Number) : undefined

  if (value.schema_version === 'workstation_control.rh_model_runtime_profile.v3') {
    const provider = value.provider
    if (provider !== 'openai' && provider !== 'antigravity') {
      throw new Error('RH model runtime profile has an invalid selection or release-local catalog binding')
    }
    const expectedRuntime = SUPPORTED_MODEL_PROVIDER_RUNTIMES[provider]
    const hasPeer = Object.hasOwn(value, 'peer_runtime')
    requireExactKeys(
      value,
      [
        'schema_version',
        'provider',
        'runtime',
        'model',
        'reasoning_effort',
        'helper_reasoning_effort',
        'native_cli_version',
        ...(provider === 'openai'
          ? ['catalog_relative_path', 'catalog_sha256']
          : ['agy_cli_relative_path', 'agy_cli_sha256']),
        ...(hasPeer ? ['peer_runtime'] : []),
      ],
      'RH model runtime profile',
    )
    if (
      profilePath !== path.join(repoRoot, MODEL_RUNTIME_PROFILE_V3_RELATIVE_PATH) ||
      value.runtime !== expectedRuntime ||
      typeof value.model !== 'string' ||
      !identifier.test(value.model) ||
      !SELECTABLE_REASONING_EFFORTS_V3.includes(
        value.reasoning_effort as (typeof SELECTABLE_REASONING_EFFORTS_V3)[number],
      ) ||
      !SELECTABLE_REASONING_EFFORTS_V3.includes(
        value.helper_reasoning_effort as (typeof SELECTABLE_REASONING_EFFORTS_V3)[number],
      ) ||
      !version ||
      !version.every(Number.isSafeInteger)
    ) {
      throw new Error('RH model runtime profile has an invalid selection or release-local runtime binding')
    }
    if (provider === 'openai') {
      if (
        typeof value.catalog_sha256 !== 'string' ||
        !/^[0-9a-f]{64}$/.test(value.catalog_sha256) ||
        !isSafeReleaseRelativePath(
          value.catalog_relative_path,
          'systems/workstation_control/services/rh-mission-host/assets/',
        )
      ) {
        throw new Error('RH model runtime profile has an invalid selection or release-local catalog binding')
      }
    } else {
      if (
        typeof value.agy_cli_sha256 !== 'string' ||
        !/^[0-9a-f]{64}$/.test(value.agy_cli_sha256) ||
        !isSafeReleaseRelativePath(
          value.agy_cli_relative_path,
          'systems/workstation_control/services/rh-mission-host/runtime/',
        )
      ) {
        throw new Error('RH model runtime profile has an invalid selection or release-local runtime binding')
      }
    }
    if (hasPeer) {
      validatePeerRuntimeProfile(value.peer_runtime)
    }
    return {
      profile: value as unknown as ModelRuntimeProfile,
      profilePath,
      profileSha256: createHash('sha256').update(bytes).digest('hex'),
    }
  }

  const explicitHelper = value.schema_version === 'workstation_control.rh_model_runtime_profile.v2'
  requireExactKeys(value, ['schema_version', 'provider', 'model', 'reasoning_effort',
    ...(explicitHelper ? ['helper_reasoning_effort'] : []), 'native_cli_version',
    'catalog_relative_path', 'catalog_sha256'], 'RH model runtime profile')
  const catalogRelative = value.catalog_relative_path
  if ((!explicitHelper && value.schema_version !== 'workstation_control.rh_model_runtime_profile.v1') || value.provider !== 'openai'
      || profilePath !== path.join(repoRoot, explicitHelper ? MODEL_RUNTIME_PROFILE_RELATIVE_PATH : LEGACY_MODEL_RUNTIME_PROFILE_RELATIVE_PATH)
      || typeof value.model !== 'string' || !identifier.test(value.model)
      || !SELECTABLE_REASONING_EFFORTS.includes(value.reasoning_effort as typeof SELECTABLE_REASONING_EFFORTS[number])
      || (explicitHelper && !SELECTABLE_REASONING_EFFORTS.includes(value.helper_reasoning_effort as typeof SELECTABLE_REASONING_EFFORTS[number]))
      || !version || !version.every(Number.isSafeInteger)
      || typeof value.catalog_sha256 !== 'string' || !/^[0-9a-f]{64}$/.test(value.catalog_sha256)
      || typeof catalogRelative !== 'string' || !catalogRelative.startsWith('systems/workstation_control/services/rh-mission-host/assets/')
      || catalogRelative.split('/').some(part => !part || part === '.' || part === '..' || !/^[A-Za-z0-9._-]+$/.test(part))) {
    throw new Error('RH model runtime profile has an invalid selection or release-local catalog binding')
  }
  return { profile: value as unknown as ModelRuntimeProfile, profilePath,
    profileSha256: createHash('sha256').update(bytes).digest('hex') }
}

export interface ReleaseModelRuntimeProfileRead {
  schema_version: 'workstation_control.rh_model_runtime_profile_read.v1'
  release_root: string
  release_sha: string
  profile_path: string
  profile_sha256: string
  profile: ModelRuntimeProfile
  /** Present on OpenAI/Codex profiles; null at runtime on Antigravity/ACP profiles. */
  catalog: { path: string; sha256: string }
  native_runtime: {
    cli_path: string
    version: string
    receipt_path: string
    receipt_sha256: string
  }
  scope: 'immutable_release_inputs_and_runtime_receipt_not_model_acceptance'
}

/** Read-only installed-owner entry: no Store, provider, native process or network. */
export function readReleaseModelRuntimeProfile(repoRootInput: string): ReleaseModelRuntimeProfileRead {
  const repoRoot = requireAbsolutePath(repoRootInput, 'RH Mission release root')
  requireRootOwnedImmutablePath(repoRoot, 'directory', 'RH Mission release root')
  if (!RELEASE_SHA.test(path.basename(repoRoot)) || fs.realpathSync.native(repoRoot) !== repoRoot) {
    throw new Error('RH Mission release root must be one exact immutable commit path')
  }
  const { profile, profilePath, profileSha256 } = readModelRuntimeProfile(repoRoot)
  if (profile.provider === 'antigravity') {
    const agyCliPath = path.join(repoRoot, profile.agy_cli_relative_path!)
    const verified = validateReleaseAntigravityRuntime(repoRoot, agyCliPath, profile.agy_cli_sha256!)
    return {
      schema_version: 'workstation_control.rh_model_runtime_profile_read.v1',
      release_root: repoRoot, release_sha: path.basename(repoRoot), profile_path: profilePath,
      profile_sha256: profileSha256, profile,
      catalog: null as unknown as { path: string; sha256: string },
      native_runtime: {
        cli_path: agyCliPath,
        version: profile.native_cli_version,
        receipt_path: verified.receiptPath,
        receipt_sha256: verified.receiptSha256,
      },
      scope: 'immutable_release_inputs_and_runtime_receipt_not_model_acceptance',
    }
  }
  const catalogPath = path.join(repoRoot, profile.catalog_relative_path)
  const context = loadPinnedCodexModelCatalog(catalogPath, profile)
  const codexCliPath = path.join(repoRoot, RELEASE_CODEX_CLI_RELATIVE_PATH)
  validateReleaseCodexRuntime(repoRoot, codexCliPath, profile.native_cli_version, context.catalogSha256,
    profile.catalog_relative_path, false)
  const receiptPath = path.join(path.dirname(codexCliPath), 'runtime-identity.json')
  return {
    schema_version: 'workstation_control.rh_model_runtime_profile_read.v1',
    release_root: repoRoot, release_sha: path.basename(repoRoot), profile_path: profilePath,
    profile_sha256: profileSha256, profile,
    catalog: { path: catalogPath, sha256: context.catalogSha256 },
    native_runtime: { cli_path: codexCliPath, version: profile.native_cli_version, receipt_path: receiptPath,
      receipt_sha256: createHash('sha256').update(fs.readFileSync(receiptPath)).digest('hex') },
    scope: 'immutable_release_inputs_and_runtime_receipt_not_model_acceptance',
  }
}

export function missionPermissionProfileId(missionId: string, releaseSha: string): string {
  const digest = createHash('sha256').update(`${missionId}\0${releaseSha}`, 'utf8').digest('hex')
  return `rh-mission-linux-${releaseSha}-${digest.slice(0, 16)}`
}

export function readMissionHostConfig(
  missionIdInput: string,
  overrides: MissionHostPathOverrides = {},
): MissionHostConfig {
  const missionId = missionIdInput.trim()
  if (!MISSION_ID.test(missionId) || missionId === '.' || missionId === '..') {
    throw new Error('mission_id contains unsupported characters')
  }
  const projectId = overrides.projectId ?? RH_PROJECT_ID
  const subject = scientificProject(projectId)
  if (scientificProjectIds.some(id => id !== projectId && missionId.startsWith(scientificProject(id).missionPrefix))) {
    throw new Error('Mission identity and scientific project launch binding disagree')
  }
  const repoRoot = requireAbsolutePath(overrides.repoRoot ?? DEFAULT_REPO_ROOT, 'RH Mission repo root')

  const missionWorkspaceRoot = requiredPath(overrides.missionWorkspaceRoot, 'Mission workspace root')
  const goalsRoot = requiredPath(overrides.goalsRoot, 'Goal workspaces root')
  const runtimeDir = requiredPath(overrides.runtimeDir, 'Mission runtime directory')
  const codexHome = requiredPath(overrides.codexHome, 'Mission Codex home')
  const lockPath = requiredPath(overrides.lockPath, 'Mission runtime lock')
  const pythonPath = requiredPath(overrides.pythonPath, 'Python executable')
  const releaseCodexCliPath = path.join(repoRoot, ...RELEASE_CODEX_CLI_RELATIVE_PATH.split('/'))
  const codexCliPath = requireAbsolutePath(overrides.codexCliPath ?? releaseCodexCliPath, 'Codex executable')
  const releaseSha = path.basename(repoRoot)
  if (!RELEASE_SHA.test(releaseSha)) {
    throw new Error('RH Mission release root must be named by one exact commit')
  }
  const missionScriptPath = path.join(repoRoot, 'scripts', 'tools', 'rh_mission.py')
  const serviceEntrypointPath = path.join(repoRoot, ...SERVICE_ENTRYPOINT_RELATIVE_PATH.split('/'))
  const missionSeedPath = path.join(repoRoot, ...subject.seedPath.split('/'))
  const missionModelProjectionPath = path.join(repoRoot, subject.projectionName)

  requireRootOwnedImmutablePath(repoRoot, 'directory', 'RH Mission release root')
  if (process.platform !== 'win32' && fs.realpathSync.native(repoRoot) !== repoRoot) {
    throw new Error('RH Mission release root must be its exact non-symlinked release path')
  }
  const { profile: modelRuntimeProfile } = readModelRuntimeProfile(repoRoot)
  const isAntigravity = modelRuntimeProfile.provider === 'antigravity'
  const expectedModelRuntime: ModelRuntime =
    modelRuntimeProfile.runtime ?? SUPPORTED_MODEL_PROVIDER_RUNTIMES[modelRuntimeProfile.provider]
  requireExisting(missionWorkspaceRoot, 'directory', 'RH Mission workspace root')
  requireExisting(pythonPath, 'file', 'Python executable')
  requireRootOwnedImmutablePath(missionScriptPath, 'file', 'RH Mission bridge')
  requireRootOwnedImmutablePath(serviceEntrypointPath, 'file', 'RH Mission Host entrypoint')
  requireRootOwnedImmutablePath(missionSeedPath, 'file', 'autonomous Mission genesis seed')
  requireRootOwnedImmutablePath(missionModelProjectionPath, 'file', 'RH Mission model projection')
  const modelProjections = loadMissionModelProjection(missionModelProjectionPath)

  let modelCatalogPath = ''
  let nativeExecutableSha256: string | undefined
  let nativeStartupRefusalQualified: true | undefined
  let agyCliPath: string | undefined
  let agyCliSha256: string | undefined
  let agyHome: string | undefined
  const agyAuthMode: AgyAuthMode | undefined = overrides.agyAuthMode ?? (isAntigravity ? 'oauth_personal' : undefined)

  if (isAntigravity) {
    const releaseAgyCliPath = path.join(repoRoot, ...modelRuntimeProfile.agy_cli_relative_path!.split('/'))
    agyCliPath = requireAbsolutePath(overrides.agyCliPath ?? releaseAgyCliPath, 'Antigravity CLI executable')
    requireExisting(agyCliPath, 'file', 'Antigravity CLI executable')
    const releaseAgyValidated = pathKey(agyCliPath) === pathKey(releaseAgyCliPath)
    if (releaseAgyValidated) {
      const verified = validateReleaseAntigravityRuntime(repoRoot, agyCliPath, modelRuntimeProfile.agy_cli_sha256!)
      agyCliSha256 = verified.cliSha256
      nativeExecutableSha256 = verified.cliSha256
    }
    agyHome = requiredPath(overrides.agyHome, 'RH Mission Antigravity home')
    if (agyAuthMode !== 'gemini_api_key') {
      requireExisting(agyHome, 'directory', 'RH Mission Antigravity home')
    }
    if (
      pathsOverlap(goalsRoot, missionWorkspaceRoot) ||
      pathsOverlap(goalsRoot, repoRoot) ||
      pathsOverlap(goalsRoot, runtimeDir) ||
      pathsOverlap(goalsRoot, agyHome) ||
      pathsOverlap(missionWorkspaceRoot, repoRoot) ||
      pathsOverlap(missionWorkspaceRoot, runtimeDir) ||
      pathsOverlap(missionWorkspaceRoot, agyHome) ||
      pathsOverlap(runtimeDir, repoRoot) ||
      pathsOverlap(runtimeDir, agyHome) ||
      pathsOverlap(repoRoot, agyHome)
    ) {
      throw new Error('RH Mission release, owner workspace, Goal workspaces, runtime, and Antigravity home paths must not overlap')
    }
  } else {
    modelCatalogPath = path.join(repoRoot, modelRuntimeProfile.catalog_relative_path)
    requireExisting(codexHome, 'directory', 'RH Mission Codex home')
    requireExisting(codexCliPath, 'file', 'Codex executable')
    const releaseRuntimeValidated = pathKey(codexCliPath) === pathKey(releaseCodexCliPath)
    nativeExecutableSha256 = releaseRuntimeValidated
      ? validateReleaseCodexRuntime(repoRoot, codexCliPath, modelRuntimeProfile.native_cli_version,
        modelRuntimeProfile.catalog_sha256, modelRuntimeProfile.catalog_relative_path, true)
      : undefined
    nativeStartupRefusalQualified = releaseRuntimeValidated && nativeExecutableSha256 !== undefined ? true : undefined
    loadPinnedCodexModelCatalog(modelCatalogPath, modelRuntimeProfile)
    if (overrides.agyCliPath) {
      agyCliPath = requireAbsolutePath(overrides.agyCliPath, 'Antigravity CLI executable')
    } else if (modelRuntimeProfile.peer_runtime?.provider === 'antigravity' && modelRuntimeProfile.peer_runtime.agy_cli_relative_path) {
      agyCliPath = path.join(repoRoot, ...modelRuntimeProfile.peer_runtime.agy_cli_relative_path.split('/'))
      agyCliSha256 = modelRuntimeProfile.peer_runtime.agy_cli_sha256
    }
    if (overrides.agyHome) {
      agyHome = requireAbsolutePath(overrides.agyHome, 'RH Mission Antigravity home')
    }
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
  }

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
    nativeExecutableSha256,
    ...(nativeStartupRefusalQualified ? { nativeStartupRefusalQualified } : {}),
    modelCatalogPath,
    modelRuntimeProfile,
    missionScriptPath,
    missionModelProjectionPath,
    missionModelProjection: modelProjections.root,
    closeoutMissionModelProjection: modelProjections.closeoutRoot,
    researchReadRequestSchema: modelProjections.researchReadRequestSchema,
    candidateA1ReviewGrantInputSchema: modelProjections.candidateA1ReviewGrantInputSchema,
    candidateA1ReviewRequestSchema: modelProjections.candidateA1ReviewRequestSchema,
    admissionCaseInputSchema: modelProjections.admissionCaseInputSchema,
    participantAdmissionCaseInputSchema: modelProjections.participantAdmissionCaseInputSchema,
    admissionGrantInputSchema: modelProjections.admissionGrantInputSchema,
    admissionRequestSchema: modelProjections.admissionRequestSchema,
    projectId,
    missionId,
    pollIntervalMs: RH_MISSION_POLL_INTERVAL_MS,
    permissionProfileId: missionPermissionProfileId(missionId, releaseSha),
    trustedMcpServerIds: RH_MISSION_TRUSTED_MCP_SERVER_IDS,
    trustedAppIds: RH_MISSION_TRUSTED_APP_IDS,
    expectedCliVersion: modelRuntimeProfile.native_cli_version,
    expectedModelProvider: modelRuntimeProfile.provider,
    expectedModelRuntime,
    expectedModel: modelRuntimeProfile.model,
    reasoningEffort: modelRuntimeProfile.reasoning_effort,
    helperReasoningEffort: modelRuntimeProfile.helper_reasoning_effort ?? modelRuntimeProfile.reasoning_effort,
    ...(agyCliPath ? { agyCliPath } : {}),
    ...(agyCliSha256 ? { agyCliSha256 } : {}),
    ...(agyHome ? { agyHome } : {}),
    ...(agyAuthMode ? { agyAuthMode } : {}),
    ...(overrides.agyGeminiBaseUrl ? { agyGeminiBaseUrl: overrides.agyGeminiBaseUrl } : {}),
    ...(overrides.agyGeminiApiKey ? { agyGeminiApiKey: overrides.agyGeminiApiKey } : {}),
    ...(modelRuntimeProfile.peer_runtime ? { peerRuntimeProfile: modelRuntimeProfile.peer_runtime } : {}),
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


/** The portable launcher accepts one signed-in Codex home. No account pool or remote launcher. */
export function readMissionHostConfigFromEnvironment(env: NodeJS.ProcessEnv = process.env): MissionHostConfig {
  if (process.platform !== 'linux' || process.geteuid?.() === 0) throw new Error('Run the Host as a dedicated unprivileged Linux user')
  const required = (key: string) => requiredEnvironmentValue(env, key)
  const repoRoot = required('RH_MISSION_HOST_REPO_ROOT')
  assertSamePath(repoRoot, DEFAULT_REPO_ROOT, 'RH_MISSION_HOST_REPO_ROOT')
  const { profile } = readModelRuntimeProfile(repoRoot)
  if (profile.provider !== PINNED_MODEL_PROVIDER || profile.model !== PINNED_MODEL ||
      profile.native_cli_version !== PINNED_CODEX_CLI_VERSION ||
      profile.reasoning_effort !== 'persistent' ||
      profile.helper_reasoning_effort !== 'persistent' || profile.peer_runtime ||
      profile.catalog_relative_path !== PINNED_MODEL_CATALOG_RELATIVE_PATH) {
    throw new Error('This standalone release requires its own single-operator Codex Persistent runtime profile')
  }
  const runtimeDir = requireAbsolutePath(required('RH_MISSION_HOST_RUNTIME_DIR'), 'runtime directory')
  const config = readMissionHostConfig(required('RH_MISSION_HOST_MISSION_ID'), {
    projectId: required('RH_MISSION_HOST_PROJECT_ID'),
    repoRoot,
    missionWorkspaceRoot: required('RH_MISSION_HOST_WORKSPACE_ROOT'),
    goalsRoot: required('RH_MISSION_HOST_GOALS_ROOT'),
    runtimeDir,
    lockPath: path.join(runtimeDir, 'runtime.lock'),
    codexHome: required('CODEX_HOME'),
    pythonPath: required('RH_MISSION_HOST_PYTHON_PATH'),
  })
  if (required('RH_MISSION_HOST_RELEASE_COMMIT') !== config.releaseSha) throw new Error('Selected release commit mismatch')
  for (const directory of [config.missionWorkspaceRoot, config.goalsRoot, config.runtimeDir, config.codexHome]) {
    const stat = fs.lstatSync(directory)
    if (!stat.isDirectory() || stat.uid !== process.geteuid?.() || (stat.mode & 0o077) !== 0 ||
        fs.realpathSync.native(directory) !== directory) {
      throw new Error('Mission state requires private, canonical, owner-only directories')
    }
  }
  if (Buffer.byteLength(path.join(runtimeDir, 'mission-control.sock')) >= 108) throw new Error('Runtime path too long for control socket')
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

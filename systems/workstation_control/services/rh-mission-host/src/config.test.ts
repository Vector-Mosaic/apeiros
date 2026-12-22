import assert from 'node:assert/strict'
import { createHash } from 'node:crypto'
import childProcess from 'node:child_process'
import fs from 'node:fs'
import os from 'node:os'
import path from 'node:path'
import test, { afterEach, beforeEach, mock } from 'node:test'
import { fileURLToPath } from 'node:url'

import {
  PINNED_CODEX_CLI_VERSION,
  PINNED_MODEL_CATALOG_RELATIVE_PATH,
  MODEL_RUNTIME_PROFILE_RELATIVE_PATH,
  RELEASE_CODEX_CLI_RELATIVE_PATH,
  assertSelectedAccountAvailable,
  readMissionHostConfig,
  researchGoalProcessConfig,
  readReleaseModelRuntimeProfile,
  type MissionHostPathOverrides,
} from './config.js'
import { modelRuntimeProfileMain } from './model-runtime-profile.js'
import { discoveryReaderFeatures } from './research-reader-guidance.js'

const RELEASE_SHA = 'a'.repeat(40)
const PINNED_MODEL_CATALOG_SOURCE = path.resolve(
  path.dirname(fileURLToPath(import.meta.url)),
  '..',
  'test-fixtures',
  `codex-model-catalog.${PINNED_CODEX_CLI_VERSION}.json`,
)

const ownedRoots = new Set<string>()
const PINNED_MODEL_CATALOG_SHA256 = createHash('sha256').update(fs.readFileSync(PINNED_MODEL_CATALOG_SOURCE)).digest('hex')
const ULTRA_CASES = [
  'valid_catalog_fresh_resume', 'valid_catalog_compaction', 'inherited_child_helper', 'missing_mapping', 'unsupported_mapping',
  'missing_ultra_support', 'ineligible_none', 'ineligible_minimal', 'ineligible_persistent',
  'ineligible_ultra', 'ineligible_custom', 'required_turn_override', 'required_config_override',
  'required_model_override', 'required_child_override', 'required_resume_override', 'generic_max_unchanged',
  'configured_mixed_child_helper', 'mixed_wrong_root', 'mixed_wrong_child',
  'required_disabled_delegation', 'required_non_v2_delegation', 'required_proactive_mode_override',
  'incomplete_process_policy', 'invalid_process_policy',
  'valid_persistent_root_and_helper', 'missing_persistent_support',
  'persistent_turn_override', 'persistent_child_override',
]
const HELPER_CASES = [
  'child_inherits_before_first_inference', 'held_family_blocks_child_inference',
  'held_family_blocks_child_tools', 'late_spawn_joins_held_family', 'child_has_distinct_custody',
  'child_command_and_code_mode_custody', 'helper_interrupt_and_resume', 'family_quiescence_census',
]
const fixtureOwnerUids = new Map<string, number>()
const nativeLstatSync = fs.lstatSync

// These fixtures represent installed release assets while compute runs as its
// unprivileged account. No prefix-wide or platform bypass: only declared exact
// fixture paths receive a modeled UID, with all other metadata/content intact.
beforeEach(() => {
  mock.method(fs, 'lstatSync', ((...args: Parameters<typeof fs.lstatSync>) => {
    const stat = Reflect.apply(nativeLstatSync, fs, args) as fs.Stats | fs.BigIntStats | undefined
    const uid = typeof args[0] === 'string' ? fixtureOwnerUids.get(args[0]) : undefined
    if (!stat || uid === undefined) return stat
    return Object.assign(Object.create(Object.getPrototypeOf(stat)), stat, {
      uid: typeof stat.uid === 'bigint' ? BigInt(uid) : uid,
    })
  }) as typeof fs.lstatSync)
})
afterEach(() => {
  mock.restoreAll()
  fixtureOwnerUids.clear()
  for (const root of ownedRoots) fs.rmSync(root, { recursive: true, force: true })
  ownedRoots.clear()
})

function oneToolProjection(
  tool: string,
  operations: string[],
  strategyContinuation: 'continue' | 'closeout' | null = null,
): Record<string, unknown> {
  const inputSchema = {
    type: 'object',
    properties: {
      operation: {
        type: 'string',
        enum: [
          'usage',
          ...operations,
        ],
      },
      input: { type: 'object' },
    },
    required: ['operation', 'input'],
    additionalProperties: false,
  }
  return {
    schema_version: 'mathematical_research.mission_model_projection.v2',
    allowed_operations: operations,
    semantic_request_schema_version: 'mathematical_research.mission_semantic_request.v1',
    input_schema: inputSchema,
    usage: {
      index: {
        schema_version: 'mathematical_research.mission_model_usage.v1',
        tool,
        status: 'ok',
        semantic_operation_count: operations.length,
        operations: operations.map((operation) => ({ operation })),
      },
      operation_guides: Object.fromEntries(
        operations.map((operation) => [
          operation,
          {
            schema_version: 'mathematical_research.mission_model_usage.v1',
            tool,
            status: 'ok',
            operation,
            input_schema: operation === 'record_strategy'
              ? {
                  type: 'object',
                  properties: {
                    mission_continuation: {
                      type: 'string',
                      enum: [strategyContinuation],
                    },
                  },
                }
              : { type: 'object' },
            examples: [{
              call: {
                operation,
                input: operation === 'record_strategy'
                  ? { mission_continuation: strategyContinuation }
                  : {},
              },
            }],
          },
        ]),
      ),
    },
  }
}

function closedSchema(
  properties: Record<string, unknown>,
  required: string[] = Object.keys(properties),
): Record<string, unknown> {
  return {
    type: 'object',
    additionalProperties: false,
    properties,
    required,
  }
}

function exactRefSchema(prefix: 'candidate' | 'evidence'): Record<string, unknown> {
  return closedSchema({
    id: { type: 'string', pattern: `^(?:${prefix}):` },
    revision: { type: 'integer', minimum: 1 },
    payload_sha256: { type: 'string', pattern: '^[0-9a-f]{64}(?![\\s\\S])' },
  })
}

function ownerArraySchema(items: Record<string, unknown>, minItems = 0): Record<string, unknown> {
  return {
    type: 'array',
    items,
    minItems,
    uniqueItems: true,
  }
}

function candidateA1ReviewProjection(): Record<string, unknown> {
  const text = { type: 'string', minLength: 1 }
  const evidenceRef = exactRefSchema('evidence')
  return {
    name: 'rh_mission_a1_review',
    grant_tool_name: 'rh_mission_a1_review_grant',
    page_tool_name: 'rh_mission_a1_review_page',
    grant_input_schema: closedSchema({
      child_thread_id: text,
      assignment: text,
      context: closedSchema({
        id: { type: 'string', pattern: '^(?:context):' },
        revision: { type: 'integer', minimum: 1 },
      }),
      candidate_ref: exactRefSchema('candidate'),
    }),
    request_schema: {
      oneOf: [
        closedSchema({ mode: { const: 'usage' } }),
        closedSchema(
          {
            mode: { const: 'retrieve' },
            page_size: { type: 'integer', minimum: 1, maximum: 50 },
            cursor: text,
          },
          ['mode'],
        ),
        closedSchema(
          {
            mode: { const: 'submit' },
            disposition: { type: 'string', enum: ['invalidated', 'admission_ready'] },
            review_finding: text,
            cited_basis: ownerArraySchema(evidenceRef),
            concrete_defects: ownerArraySchema(
              closedSchema({
                exact_defect: text,
                affected_scope: text,
                sufficiency_basis: text,
              }),
            ),
            no_remaining_material_objection: { type: 'boolean' },
            limitations: ownerArraySchema(text),
            non_inferences: ownerArraySchema(text),
          },
          ['mode', 'disposition', 'review_finding', 'no_remaining_material_objection'],
        ),
      ],
    },
  }
}

// Use the release sealer's actual Core projections. Each drift case mutates its own fresh copy.
const ownerProjections = childProcess.execFileSync(process.env.RH_MISSION_HOST_PYTHON_PATH ?? 'python3', ['-I', '-B', '-c', [
  'import json, sys',
  'sys.path.insert(0, sys.argv[1])',
  'from research_core.mission_operation_contract import project_mission_host_model_projection',
  'from research_core.research_model import deep_thaw',
  'projection = project_mission_host_model_projection()',
  'print(json.dumps({key: deep_thaw(projection[key]) for key in ("research_read_tool", "admission_tool")}))',
].join('\n'), path.resolve(path.dirname(PINNED_MODEL_CATALOG_SOURCE),
  '../../../../../systems/mathematical_research/packages/research_core')], { encoding: 'utf8' })

function ownerProjection(name: 'research_read_tool' | 'admission_tool'): Record<string, unknown> {
  return (JSON.parse(ownerProjections) as Record<typeof name, Record<string, unknown>>)[name]
}

function modelProjection(): Record<string, unknown> {
  const rootOperations = [
    'orient',
    'retrieve',
    'record_context',
    'interpret_material',
    'record_candidate',
    'record_branch',
    'synthesize',
    'record_strategy',
    'checkpoint',
  ]
  return {
    schema_version: 'mathematical_research.mission_host_model_projection.v1',
    root_tool: {
      name: 'rh_mission',
      model_projection: oneToolProjection('rh_mission', rootOperations, 'continue'),
    },
    closeout_root_tool: {
      name: 'rh_mission',
      model_projection: oneToolProjection(
        'rh_mission',
        ['record_strategy', 'checkpoint'],
        'closeout',
      ),
    },
    research_read_tool: ownerProjection('research_read_tool'),
    candidate_a1_review_tool: candidateA1ReviewProjection(),
    admission_tool: ownerProjection('admission_tool'),
  }
}

type Fixture = {
  root: string
  repoRoot: string
  overrides: MissionHostPathOverrides
  projectionPath: string
  modelCatalogPath: string
  modelProfilePath: string
}

function fixture(): Fixture {
  const root = fs.mkdtempSync(path.join(os.tmpdir(), 'rh-mission-config-'))
  ownedRoots.add(root)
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
  const missionSeedPath = path.join(
    repoRoot,
    'systems',
    'mathematical_research',
    'contracts',
    'rh_autonomous_mission_seed.v1.json',
  )
  const projectionPath = path.join(repoRoot, '.vector-mosaic-rh-mission-model-projection.json')
  const modelCatalogPath = path.join(repoRoot, ...PINNED_MODEL_CATALOG_RELATIVE_PATH.split('/'))
  const modelProfilePath = path.join(repoRoot, MODEL_RUNTIME_PROFILE_RELATIVE_PATH)
  const pythonPath = path.join(root, 'python3')
  const codexCliPath = path.join(root, 'codex')
  for (const filePath of [
    missionScriptPath,
    entrypointPath,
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
  fs.writeFileSync(missionSeedPath, '{}\n')
  fs.writeFileSync(projectionPath, `${JSON.stringify(modelProjection())}\n`)
  fs.writeFileSync(modelCatalogPath, fs.readFileSync(PINNED_MODEL_CATALOG_SOURCE))
  fs.writeFileSync(modelProfilePath, JSON.stringify({
    schema_version: 'workstation_control.rh_model_runtime_profile.v2',
    provider: 'openai', model: 'gpt-6.3-astra', reasoning_effort: 'ultra', helper_reasoning_effort: 'ultra',
    native_cli_version: PINNED_CODEX_CLI_VERSION, catalog_relative_path: PINNED_MODEL_CATALOG_RELATIVE_PATH,
    catalog_sha256: PINNED_MODEL_CATALOG_SHA256,
  }))
  fs.writeFileSync(pythonPath, '')
  fs.writeFileSync(codexCliPath, '')
  for (const immutablePath of [repoRoot, missionScriptPath, entrypointPath, missionSeedPath, projectionPath, modelCatalogPath, modelProfilePath]) {
    fixtureOwnerUids.set(immutablePath, 0)
  }
  return {
    root,
    repoRoot,
    projectionPath,
    modelCatalogPath,
    modelProfilePath,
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

function releaseNativeFixture(built: Fixture): Readonly<{
  executable: string
  companion: string
  receipt: string
  managedPatch: string
  managedVerifier: string
  ultraPatch: string
  ultraVerifier: string
  helperPatch: string
  helperVerifier: string
  runtimePolicyPatch: string
}> {
  const executable = path.join(built.repoRoot, ...RELEASE_CODEX_CLI_RELATIVE_PATH.split('/'))
  const companion = path.join(path.dirname(executable), 'codex-code-mode-host')
  const receipt = path.join(path.dirname(executable), 'runtime-identity.json')
  const patch = path.join(built.repoRoot, 'systems', 'workstation_control', 'ops', 'native_codex', 'inherit_dynamic_tools.patch')
  const managedPatch = path.join(path.dirname(patch), 'managed_participant_control.patch')
  const managedVerifier = path.join(path.dirname(patch), 'verify_managed_participant_control.py')
  const ultraPatch = path.join(path.dirname(patch), 'ultra_effort_fail_closed.patch')
  const ultraVerifier = path.join(path.dirname(patch), 'verify_ultra_effort.py')
  const helperPatch = path.join(path.dirname(patch), 'native_helper_lifecycle.patch')
  const helperVerifier = path.join(path.dirname(patch), 'verify_native_helper_lifecycle.mjs')
  const runtimePolicyPatch = path.join(path.dirname(patch), 'runtime_policy_input.patch')
  const overloadPatch = path.join(path.dirname(patch), 'overload_recovery.patch')
  const inferencePatch = path.join(path.dirname(patch), 'inference_admission.patch')
  for (const file of [executable, companion, receipt, patch, managedPatch, managedVerifier, ultraPatch, ultraVerifier,
    helperPatch, helperVerifier, runtimePolicyPatch, overloadPatch, inferencePatch]) {
    fs.mkdirSync(path.dirname(file), { recursive: true })
    fixtureOwnerUids.set(file, 0)
  }
  fs.writeFileSync(executable, 'fixture native CLI\n', { mode: 0o755 })
  fs.writeFileSync(companion, 'fixture code-mode companion\n', { mode: 0o755 })
  fs.writeFileSync(patch, 'fixture admitted native patch\n')
  fs.writeFileSync(managedPatch, 'fixture managed participant control patch\n')
  fs.writeFileSync(managedVerifier, '# fixture actual managed participant verifier\n')
  fs.writeFileSync(ultraPatch, 'fixture native fail-closed Ultra patch\n')
  fs.writeFileSync(ultraVerifier, '# fixture actual Ultra verifier\n')
  fs.writeFileSync(helperPatch, 'fixture native helper family patch\n')
  fs.writeFileSync(helperVerifier, '// fixture actual native helper family verifier\n')
  fs.writeFileSync(runtimePolicyPatch, 'fixture native runtime-policy input patch\n')
  fs.writeFileSync(overloadPatch, 'fixture native overload recovery patch\n')
  fs.writeFileSync(inferencePatch, 'fixture native inference admission patch\n')
  fs.writeFileSync(receipt, JSON.stringify({
    schema: 'rh-native-codex-build.v1', status: 'passed', build_passed: true,
    source_ref: RELEASE_SHA, upstream_version: PINNED_CODEX_CLI_VERSION,
    version_output: `codex-cli ${PINNED_CODEX_CLI_VERSION}`,
    patch_sha256: createHash('sha256').update(fs.readFileSync(patch)).digest('hex'),
    managed_patch_id: 'rh-managed-participant-control-v1',
    managed_patch_file: 'managed_participant_control.patch',
    managed_patch_sha256: createHash('sha256').update(fs.readFileSync(managedPatch)).digest('hex'),
    managed_regression_recipe: {
      name: 'managed_participant_control_and_custody', file: 'verify_managed_participant_control.py', cases: 2,
      schema: 'rh.managed_participant_control.v1', case_names: ['non_tty_fence_and_custody', 'pty_fence_and_custody'],
      runtime_policy_input: {
        version: 1, status: 'passed', actors: ['other', 'target'],
        canonical_developer_messages: 2, provider_developer_observations: 2,
        reconcile_no_duplicates: true, kind_mismatch_rejections: 6,
        held_provider_requests: 0, legacy_user_role_verified: true,
      },
    },
    managed_regression: { name: 'managed_participant_control_and_custody', passed: 2, failed: 0, ignored: 0 },
    managed_regression_file_sha256: createHash('sha256').update(fs.readFileSync(managedVerifier)).digest('hex'),
    managed_regression_result_sha256: 'b'.repeat(64),
    runtime_policy_patch_id: 'rh-managed-runtime-policy-input-v1',
    runtime_policy_patch_file: 'runtime_policy_input.patch',
    runtime_policy_patch_sha256: createHash('sha256').update(fs.readFileSync(runtimePolicyPatch)).digest('hex'),
    overload_patch_id: 'rh-overload-recovery-v1',
    overload_patch_file: 'overload_recovery.patch',
    overload_patch_sha256: createHash('sha256').update(fs.readFileSync(overloadPatch)).digest('hex'),
    inference_patch_id: 'rh-inference-admission-v1',
    inference_patch_file: 'inference_admission.patch',
    inference_patch_sha256: createHash('sha256').update(fs.readFileSync(inferencePatch)).digest('hex'),
    ultra_patch_id: 'rh-ultra-effort-fail-closed-v1',
    ultra_patch_file: 'ultra_effort_fail_closed.patch',
    ultra_patch_sha256: createHash('sha256').update(fs.readFileSync(ultraPatch)).digest('hex'),
    ultra_regression_recipe: {
      name: 'ultra_effort_fail_closed', file: 'verify_ultra_effort.py', schema: 'rh.ultra_effort.v1',
      policy: 'explicit_catalog_mapping_no_fallback_v1', catalog_file: PINNED_MODEL_CATALOG_RELATIVE_PATH,
      cases: ULTRA_CASES.length, case_names: ULTRA_CASES,
    },
    ultra_regression: { name: 'ultra_effort_fail_closed', passed: ULTRA_CASES.length, failed: 0, ignored: 0 },
    ultra_catalog_sha256: PINNED_MODEL_CATALOG_SHA256,
    ultra_regression_file_sha256: createHash('sha256').update(fs.readFileSync(ultraVerifier)).digest('hex'),
    ultra_regression_result_sha256: 'c'.repeat(64),
    helper_patch_id: 'rh_native_helper_family_custody_v1',
    helper_patch_file: 'native_helper_lifecycle.patch',
    helper_patch_sha256: createHash('sha256').update(fs.readFileSync(helperPatch)).digest('hex'),
    helper_regression_recipe: {
      name: 'native-helper-lifecycle', file: 'verify_native_helper_lifecycle.mjs',
      schema: 'workstation_control.native_helper_lifecycle_verification.v1',
      policy: 'parent_owned_family_custody_v1', catalog_file: PINNED_MODEL_CATALOG_RELATIVE_PATH,
      reasoning_policies: [{ rootEffort: 'ultra', helperEffort: 'ultra' }, { rootEffort: 'ultra', helperEffort: 'max' }],
      cold_recovery: { case: 'helper_interrupt_and_resume', helperEffort: 'max' },
      cases: HELPER_CASES.length, case_names: HELPER_CASES,
    },
    helper_regression: { name: 'native-helper-lifecycle', passed: HELPER_CASES.length, failed: 0, ignored: 0 },
    helper_catalog_sha256: PINNED_MODEL_CATALOG_SHA256,
    helper_regression_file_sha256: createHash('sha256').update(fs.readFileSync(helperVerifier)).digest('hex'),
    helper_regression_result_sha256: 'd'.repeat(64),
    binary_names: ['codex', 'codex-code-mode-host'],
    binaries: Object.fromEntries([executable, companion].map((file) => [path.basename(file), {
      sha256: createHash('sha256').update(fs.readFileSync(file)).digest('hex'),
      size_bytes: fs.statSync(file).size,
    }])),
    regression: { passed: 1, failed: 0, ignored: 0 },
  }))
  return { executable, companion, receipt, managedPatch, managedVerifier, ultraPatch, ultraVerifier,
    helperPatch, helperVerifier, runtimePolicyPatch }
}

test('config selects the release-local patched Codex closure without a global fallback', () => {
  const built = fixture()
  const runtime = releaseNativeFixture(built)
  const config = readMissionHostConfig('mission.rh', { ...built.overrides, codexCliPath: undefined })
  assert.equal(config.codexCliPath, runtime.executable)
  const runtimeDigest = createHash('sha256').update(fs.readFileSync(runtime.executable)).digest('hex')
  assert.equal(researchGoalProcessConfig(config).nativeExecutableSha256, runtimeDigest)
  assert.equal(researchGoalProcessConfig(config).nativeStartupRefusalQualified, true)
  assert.equal(config.expectedCliVersion, PINNED_CODEX_CLI_VERSION)
  assert.equal(config.expectedModel, 'gpt-6.3-astra')
  assert.equal(config.codexHome, built.overrides.codexHome)
  fs.unlinkSync(runtime.executable)
  assert.throws(() => readMissionHostConfig('mission.rh', { ...built.overrides, codexCliPath: undefined }), /Codex executable does not exist/)
  // Explicit fixture injection remains available; production does not use it.
  assert.equal(readMissionHostConfig('mission.rh', built.overrides).codexCliPath, built.overrides.codexCliPath)
  assert.equal(researchGoalProcessConfig(readMissionHostConfig('mission.rh', built.overrides)).nativeExecutableSha256, undefined)
  assert.equal(researchGoalProcessConfig(readMissionHostConfig('mission.rh', built.overrides)).nativeStartupRefusalQualified, undefined)
})


test('standalone readback checks the bytes of both executables even when a substitution preserves size', () => {
  for (const key of ['executable', 'companion'] as const) {
    const built = fixture()
    const binary = releaseNativeFixture(built)[key]
    const content = fs.readFileSync(binary)
    content[0] = content[0]! ^ 1
    fs.chmodSync(binary, 0o700)
    fs.writeFileSync(binary, content)
    fs.chmodSync(binary, 0o500)
    assert.throws(() => readReleaseModelRuntimeProfile(built.repoRoot), /differs from its immutable installed closure/)
  }
})

test('one dedicated Codex home rejects public or redirected operator state', () => {
  const built = fixture()
  const home = built.overrides.codexHome!
  fs.chmodSync(home, 0o700)
  assertSelectedAccountAvailable(home)
  fs.symlinkSync(home, home + '-link')
  assert.throws(() => assertSelectedAccountAvailable(home + '-link'), /owner-only/)
  fs.chmodSync(home, 0o755)
  assert.throws(() => assertSelectedAccountAvailable(home), /owner-only/)
})

test('config rejects incomplete or mismatched release-local native identity without reading another binary', () => {
  for (const defect of ['receipt', 'upstream', 'version_output', 'patch', 'companion'] as const) {
    const built = fixture()
    const runtime = releaseNativeFixture(built)
    if (defect === 'companion') {
      fs.unlinkSync(runtime.companion)
    } else {
      const receipt = JSON.parse(fs.readFileSync(runtime.receipt, 'utf8'))
      if (defect === 'receipt') receipt.status = 'running'
      if (defect === 'upstream') receipt.upstream_version = '0.177.2'
      if (defect === 'version_output') receipt.version_output = 'codex-cli 0.177.2'
      if (defect === 'patch') receipt.patch_sha256 = '0'.repeat(64)
      fs.writeFileSync(runtime.receipt, JSON.stringify(receipt))
    }
    assert.throws(() => readMissionHostConfig('mission.rh', { ...built.overrides, codexCliPath: undefined }),
      /RH release-native/)
  }
})

test('config rejects an older qualified native product without managed-participant qualification', () => {
  const built = fixture()
  const runtime = releaseNativeFixture(built)
  const receipt = JSON.parse(fs.readFileSync(runtime.receipt, 'utf8'))
  for (const key of Object.keys(receipt)) if (key.startsWith('managed_')) delete receipt[key]
  fs.writeFileSync(runtime.receipt, JSON.stringify(receipt))
  assert.throws(() => readMissionHostConfig('mission.rh', { ...built.overrides, codexCliPath: undefined }),
    /lacks completed managed-participant control qualification/)
})

test('config binds managed native qualification to its release patch, verifier and passing cases', () => {
  for (const defect of [
    'patch_id', 'patch_file', 'patch_bytes', 'verifier_bytes', 'verifier_name',
    'verifier_file', 'verifier_schema', 'case_names', 'case_count', 'missing_case', 'failed_case', 'ignored_case', 'result_digest',
  ] as const) {
    const built = fixture()
    const runtime = releaseNativeFixture(built)
    const receipt = JSON.parse(fs.readFileSync(runtime.receipt, 'utf8'))
    if (defect === 'patch_id') receipt.managed_patch_id = 'another-extension'
    if (defect === 'patch_file') receipt.managed_patch_file = 'another.patch'
    if (defect === 'patch_bytes') fs.appendFileSync(runtime.managedPatch, 'changed\n')
    if (defect === 'verifier_bytes') fs.appendFileSync(runtime.managedVerifier, '# changed\n')
    if (defect === 'verifier_name') receipt.managed_regression_recipe.name = 'another-check'
    if (defect === 'verifier_file') receipt.managed_regression_recipe.file = 'another_check.py'
    if (defect === 'verifier_schema') receipt.managed_regression_recipe.schema = 'another-check.v1'
    if (defect === 'case_names') receipt.managed_regression_recipe.case_names = ['non_tty_fence_and_custody', 'non_tty_fence_and_custody']
    if (defect === 'case_count') receipt.managed_regression_recipe.cases += 1
    if (defect === 'missing_case') { receipt.managed_regression_recipe.cases = 1; receipt.managed_regression.passed = 1 }
    if (defect === 'failed_case') receipt.managed_regression.failed = 1
    if (defect === 'ignored_case') receipt.managed_regression.ignored = 1
    if (defect === 'result_digest') receipt.managed_regression_result_sha256 = 'not-a-digest'
    fs.writeFileSync(runtime.receipt, JSON.stringify(receipt))
    assert.throws(() => readMissionHostConfig('mission.rh', { ...built.overrides, codexCliPath: undefined }),
      /RH release-native.*managed-participant/, defect)
  }
})

test('config preserves original native build provenance for a compatible later Host release', () => {
  const built = fixture()
  const runtime = releaseNativeFixture(built)
  const receipt = JSON.parse(fs.readFileSync(runtime.receipt, 'utf8'))
  receipt.source_ref = 'c'.repeat(40)
  fs.writeFileSync(runtime.receipt, JSON.stringify(receipt))
  const config = readMissionHostConfig('mission.rh', { ...built.overrides, codexCliPath: undefined })
  assert.equal(config.releaseSha, RELEASE_SHA)
  assert.equal(JSON.parse(fs.readFileSync(runtime.receipt, 'utf8')).source_ref, 'c'.repeat(40))
})

test('config rejects older native receipts that cannot establish fail-closed Ultra', () => {
  const built = fixture()
  const runtime = releaseNativeFixture(built)
  const receipt = JSON.parse(fs.readFileSync(runtime.receipt, 'utf8'))
  for (const key of Object.keys(receipt)) if (key.startsWith('ultra_')) delete receipt[key]
  fs.writeFileSync(runtime.receipt, JSON.stringify(receipt))
  assert.throws(() => readMissionHostConfig('mission.rh', { ...built.overrides, codexCliPath: undefined }),
    /lacks completed fail-closed Ultra qualification/)
})

test('config binds Ultra qualification to the exact catalog, patch, verifier and completed cases', () => {
  for (const defect of ['patch_id', 'patch_file', 'patch_bytes', 'verifier_bytes', 'verifier_name',
    'verifier_file', 'verifier_schema', 'policy', 'catalog_file', 'catalog_digest', 'case_names', 'empty_case_name',
    'case_count', 'empty_suite', 'missing_case', 'failed_case', 'ignored_case', 'result_digest'] as const) {
    const built = fixture()
    const runtime = releaseNativeFixture(built)
    const receipt = JSON.parse(fs.readFileSync(runtime.receipt, 'utf8'))
    if (defect === 'patch_id') receipt.ultra_patch_id = 'another-extension'
    if (defect === 'patch_file') receipt.ultra_patch_file = 'another.patch'
    if (defect === 'patch_bytes') fs.appendFileSync(runtime.ultraPatch, 'changed\n')
    if (defect === 'verifier_bytes') fs.appendFileSync(runtime.ultraVerifier, '# changed\n')
    if (defect === 'verifier_name') receipt.ultra_regression_recipe.name = 'another-check'
    if (defect === 'verifier_file') receipt.ultra_regression_recipe.file = 'another_check.py'
    if (defect === 'verifier_schema') receipt.ultra_regression_recipe.schema = 'another-check.v1'
    if (defect === 'policy') receipt.ultra_regression_recipe.policy = 'allow_fallback'
    if (defect === 'catalog_file') receipt.ultra_regression_recipe.catalog_file = 'other-catalog.json'
    if (defect === 'catalog_digest') receipt.ultra_catalog_sha256 = '0'.repeat(64)
    if (defect === 'case_names') receipt.ultra_regression_recipe.case_names[0] = receipt.ultra_regression_recipe.case_names[1]
    if (defect === 'empty_case_name') receipt.ultra_regression_recipe.case_names[0] = ''
    if (defect === 'case_count') receipt.ultra_regression_recipe.cases += 1
    if (defect === 'empty_suite') {
      receipt.ultra_regression_recipe.cases = 0
      receipt.ultra_regression_recipe.case_names = []
      receipt.ultra_regression.passed = 0
    }
    if (defect === 'missing_case') receipt.ultra_regression.passed -= 1
    if (defect === 'failed_case') receipt.ultra_regression.failed = 1
    if (defect === 'ignored_case') receipt.ultra_regression.ignored = 1
    if (defect === 'result_digest') receipt.ultra_regression_result_sha256 = 'not-a-digest'
    fs.writeFileSync(runtime.receipt, JSON.stringify(receipt))
    assert.throws(() => readMissionHostConfig('mission.rh', { ...built.overrides, codexCliPath: undefined }),
      /RH release-native.*Ultra/, defect)
  }
})

test('config accepts the complete staging-owned Ultra inventory without duplicating its case names', () => {
  const built = fixture()
  const runtime = releaseNativeFixture(built)
  const receipt = JSON.parse(fs.readFileSync(runtime.receipt, 'utf8'))
  receipt.ultra_regression_recipe.case_names.push('additional_native_coverage')
  receipt.ultra_regression_recipe.cases += 1
  receipt.ultra_regression.passed += 1
  fs.writeFileSync(runtime.receipt, JSON.stringify(receipt))
  assert.doesNotThrow(() => readMissionHostConfig('mission.rh', { ...built.overrides, codexCliPath: undefined }))
})

test('managed Host requires helper family qualification while generic profile readback does not', () => {
  const built = fixture()
  const runtime = releaseNativeFixture(built)
  const receipt = JSON.parse(fs.readFileSync(runtime.receipt, 'utf8'))
  for (const key of Object.keys(receipt)) if (key.startsWith('helper_')) delete receipt[key]
  fs.writeFileSync(runtime.receipt, JSON.stringify(receipt))
  fs.unlinkSync(runtime.helperPatch)
  fs.unlinkSync(runtime.helperVerifier)
  assert.equal(readReleaseModelRuntimeProfile(built.repoRoot).profile.reasoning_effort, 'ultra')
  assert.throws(() => readMissionHostConfig('mission.rh', { ...built.overrides, codexCliPath: undefined }),
    /lacks completed managed helper family qualification/)
})

test('managed Host requires the fifth runtime-policy patch and qualification without imposing it on generic formal readback', () => {
  const built = fixture()
  const runtime = releaseNativeFixture(built)
  const receipt = JSON.parse(fs.readFileSync(runtime.receipt, 'utf8'))
  for (const key of Object.keys(receipt)) if (key.startsWith('runtime_policy_')) delete receipt[key]
  delete receipt.managed_regression_recipe.runtime_policy_input
  fs.writeFileSync(runtime.receipt, JSON.stringify(receipt))
  fs.unlinkSync(runtime.runtimePolicyPatch)
  assert.equal(readReleaseModelRuntimeProfile(built.repoRoot).profile.reasoning_effort, 'ultra')
  assert.throws(() => readMissionHostConfig('mission.rh', { ...built.overrides, codexCliPath: undefined }),
    /lacks completed managed runtime-policy input qualification/)
})

test('managed Host binds both admission patches while ordinary profile readback remains independent', () => {
  for (const key of ['overload', 'inference']) {
    for (const defect of ['id', 'file', 'bytes', 'sha256', 'missing', 'legacy']) {
      const built = fixture()
      const runtime = releaseNativeFixture(built)
      const receipt = JSON.parse(fs.readFileSync(runtime.receipt, 'utf8'))
      const file = path.join(path.dirname(runtime.runtimePolicyPatch), receipt[`${key}_patch_file`])
      if (defect === 'bytes') fs.appendFileSync(file, 'changed\n')
      else if (defect === 'missing') fs.unlinkSync(file)
      else if (defect === 'legacy') {
        for (const field of Object.keys(receipt)) if (field.startsWith(`${key}_patch_`)) delete receipt[field]
      } else receipt[`${key}_patch_${defect}`] = defect === 'sha256' ? '0'.repeat(64) : 'another.patch'
      fs.writeFileSync(runtime.receipt, JSON.stringify(receipt))
      assert.equal(readReleaseModelRuntimeProfile(built.repoRoot).profile.reasoning_effort, 'ultra')
      assert.throws(() => readMissionHostConfig('mission.rh', { ...built.overrides, codexCliPath: undefined }),
        new RegExp(`RH release-native ${key} patch`), defect)
    }
  }
})

test('managed runtime-policy input admission binds the actual patch and every verifier proof field', () => {
  const changedProofFields: Record<string, unknown> = {
    version: 2, status: 'incomplete', actors: ['target'], canonical_developer_messages: 1,
    provider_developer_observations: 1, reconcile_no_duplicates: 1, kind_mismatch_rejections: 5,
    held_provider_requests: 1, legacy_user_role_verified: false, extra: true,
  }
  for (const defect of ['patch_id', 'patch_file', 'patch_bytes', 'patch_digest', 'missing_patch',
    'missing_proof', ...Object.keys(changedProofFields)]) {
    const built = fixture()
    const runtime = releaseNativeFixture(built)
    const receipt = JSON.parse(fs.readFileSync(runtime.receipt, 'utf8'))
    if (defect === 'patch_id') receipt.runtime_policy_patch_id = 'another-extension'
    else if (defect === 'patch_file') receipt.runtime_policy_patch_file = 'another.patch'
    else if (defect === 'patch_bytes') fs.appendFileSync(runtime.runtimePolicyPatch, 'changed\n')
    else if (defect === 'patch_digest') receipt.runtime_policy_patch_sha256 = '0'.repeat(64)
    else if (defect === 'missing_patch') fs.unlinkSync(runtime.runtimePolicyPatch)
    else if (defect === 'missing_proof') delete receipt.managed_regression_recipe.runtime_policy_input
    else receipt.managed_regression_recipe.runtime_policy_input[defect] = changedProofFields[defect]
    fs.writeFileSync(runtime.receipt, JSON.stringify(receipt))
    assert.throws(() => readMissionHostConfig('mission.rh', { ...built.overrides, codexCliPath: undefined }),
      /RH release-native.*runtime-policy input/, defect)
  }
})

test('managed Host binds helper family qualification to its exact sources and completed cases', () => {
  for (const defect of ['patch_id', 'patch_file', 'patch_bytes', 'verifier_bytes', 'verifier_name',
    'verifier_file', 'verifier_schema', 'policy', 'reasoning_policies', 'cold_recovery_case', 'cold_recovery_effort',
    'catalog_file', 'catalog_digest', 'case_names',
    'case_count', 'missing_case', 'failed_case', 'ignored_case', 'result_digest'] as const) {
    const built = fixture()
    const runtime = releaseNativeFixture(built)
    const receipt = JSON.parse(fs.readFileSync(runtime.receipt, 'utf8'))
    if (defect === 'patch_id') receipt.helper_patch_id = 'another-extension'
    if (defect === 'patch_file') receipt.helper_patch_file = 'another.patch'
    if (defect === 'patch_bytes') fs.appendFileSync(runtime.helperPatch, 'changed\n')
    if (defect === 'verifier_bytes') fs.appendFileSync(runtime.helperVerifier, '// changed\n')
    if (defect === 'verifier_name') receipt.helper_regression_recipe.name = 'another-check'
    if (defect === 'verifier_file') receipt.helper_regression_recipe.file = 'another_check.mjs'
    if (defect === 'verifier_schema') receipt.helper_regression_recipe.schema = 'another-check.v1'
    if (defect === 'policy') receipt.helper_regression_recipe.policy = 'unowned_helpers'
    if (defect === 'reasoning_policies') receipt.helper_regression_recipe.reasoning_policies.pop()
    if (defect === 'cold_recovery_case') receipt.helper_regression_recipe.cold_recovery.case = 'another-case'
    if (defect === 'cold_recovery_effort') receipt.helper_regression_recipe.cold_recovery.helperEffort = 'ultra'
    if (defect === 'catalog_file') receipt.helper_regression_recipe.catalog_file = 'other-catalog.json'
    if (defect === 'catalog_digest') receipt.helper_catalog_sha256 = '0'.repeat(64)
    if (defect === 'case_names') receipt.helper_regression_recipe.case_names[0] = 'unqualified-case'
    if (defect === 'case_count') receipt.helper_regression_recipe.cases += 1
    if (defect === 'missing_case') receipt.helper_regression.passed -= 1
    if (defect === 'failed_case') receipt.helper_regression.failed = 1
    if (defect === 'ignored_case') receipt.helper_regression.ignored = 1
    if (defect === 'result_digest') receipt.helper_regression_result_sha256 = 'not-a-digest'
    fs.writeFileSync(runtime.receipt, JSON.stringify(receipt))
    assert.throws(() => readMissionHostConfig('mission.rh', { ...built.overrides, codexCliPath: undefined }),
      /RH release-native.*helper family/, defect)
  }
})

test('config retains foreign-owner and writable-mode rejection with exact fixture ownership doubles', {
  skip: process.platform === 'win32',
}, () => {
  const built = fixture()
  // Deliberately model the wrong owner: the same production guard must reject it.
  fixtureOwnerUids.set(built.modelCatalogPath, 12345)
  assert.throws(() => readMissionHostConfig('mission.rh', built.overrides), /pinned Codex model catalog must be root-owned/)
  fixtureOwnerUids.set(built.modelCatalogPath, 0)
  const originalMode = fs.statSync(built.modelCatalogPath).mode & 0o777
  try {
    fs.chmodSync(built.modelCatalogPath, originalMode | 0o020)
    assert.throws(() => readMissionHostConfig('mission.rh', built.overrides), /pinned Codex model catalog must be root-owned and not group\/world writable/)
  } finally {
    fs.chmodSync(built.modelCatalogPath, originalMode)
  }
  assert.equal(readMissionHostConfig('mission.rh', built.overrides).modelCatalogPath, built.modelCatalogPath)
})

test('config applies no repository length ceiling to a path-safe Mission identity', () => {
  const built = fixture()
  const missionId = `mission.${'research-lineage.'.repeat(20)}rh`

  const config = readMissionHostConfig(missionId, built.overrides)

  assert.equal(config.missionId, missionId)
})

test('profile readback authenticates installed native inputs without running a native process', (t) => {
  const built = fixture()
  try {
    releaseNativeFixture(built)
    t.mock.method(childProcess, 'execFileSync', () => { throw new Error('Profile readback must not execute a process') })
    const read = readReleaseModelRuntimeProfile(built.repoRoot)
    assert.equal(read.release_root, built.repoRoot)
    assert.equal(read.release_sha, RELEASE_SHA)
    assert.equal(read.profile_sha256, createHash('sha256').update(fs.readFileSync(built.modelProfilePath)).digest('hex'))
    assert.equal(read.profile.model, 'gpt-6.3-astra')
    assert.equal(read.catalog.sha256, PINNED_MODEL_CATALOG_SHA256)
    assert.equal(read.native_runtime.version, '0.177.4')
    const installedWrapper = path.join(built.repoRoot, 'systems/workstation_control/services/rh-mission-host/dist/model-runtime-profile.js')
    assert.deepEqual(modelRuntimeProfileMain(['--release-root', built.repoRoot], installedWrapper), read)
    assert.throws(() => modelRuntimeProfileMain(['--release-root', path.join(built.root, 'b'.repeat(40))], installedWrapper), /differs from this installed Host owner/)
    assert.throws(() => modelRuntimeProfileMain(['--release-root', built.repoRoot, '--model', 'other'], installedWrapper), /Expected only/)
    assert.equal((modelRuntimeProfileMain(['--help']) as { effects: string }).effects.includes('no Store'), true)
    const profile = JSON.parse(fs.readFileSync(built.modelProfilePath, 'utf8'))
    profile.native_cli_version = '0.177.3'
    fs.writeFileSync(built.modelProfilePath, JSON.stringify(profile))
    assert.throws(() => readReleaseModelRuntimeProfile(built.repoRoot), /completed pinned runtime/)
  } finally { fs.rmSync(built.root, { recursive: true, force: true }) }
})

test('profile selection rejects redirected catalogs, unsupported policy and unsafe custody', () => {
  const built = fixture()
  try {
    const original = fs.readFileSync(built.modelProfilePath)
    for (const changed of [
      { provider: 'other-provider' }, { model: 'model with spaces' }, { native_cli_version: '0.154' },
      { reasoning_effort: 'unknown' }, { helper_reasoning_effort: 'unknown' }, { helper_reasoning_effort: undefined },
      { catalog_relative_path: 'systems/workstation_control/services/rh-mission-host/assets/../outside.json' },
      { qualified: true },
    ]) {
      fs.writeFileSync(built.modelProfilePath, JSON.stringify({ ...JSON.parse(original.toString('utf8')), ...changed }))
      assert.throws(() => readMissionHostConfig('mission.rh', built.overrides), /profile/)
    }
    fs.writeFileSync(built.modelProfilePath, original)
    fixtureOwnerUids.set(built.modelProfilePath, 12345)
    assert.throws(() => readMissionHostConfig('mission.rh', built.overrides), /profile must be root-owned/)
    fixtureOwnerUids.set(built.modelProfilePath, 0)
    const actualCatalog = path.join(built.root, 'outside-catalog.json')
    fs.renameSync(built.modelCatalogPath, actualCatalog)
    fs.symlinkSync(actualCatalog, built.modelCatalogPath)
    assert.throws(() => readMissionHostConfig('mission.rh', built.overrides), /must not be a symbolic link/)
  } finally { fs.rmSync(built.root, { recursive: true, force: true }) }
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
  catalog.models[0]!.default_reasoning_level = 'unsupported'
  fs.writeFileSync(built.modelCatalogPath, JSON.stringify(catalog))
  assert.throws(
    () => readMissionHostConfig('mission.rh', built.overrides),
    /exact selected model\/effort policy/,
  )
})

test('config rejects a catalog that requires a newer Codex client before launch', () => {
  const [major, minor, patch] = PINNED_CODEX_CLI_VERSION.split('.').map(Number) as [number, number, number]
  for (const version of [`${major}.${minor}.${patch + 1}`, `${major}.${minor + 1}.0`, `${major + 1}.0.0`]) {
    const built = fixture()
    const catalog = JSON.parse(fs.readFileSync(built.modelCatalogPath, 'utf8'))
    catalog.models[0].minimal_client_version = version
    fs.writeFileSync(built.modelCatalogPath, JSON.stringify(catalog))
    assert.throws(
      () => readMissionHostConfig('mission.rh', built.overrides),
      /below the model catalog minimal_client_version/,
    )
  }
})

test('config validates a minimum client version when authentic catalog metadata declares one', () => {
  for (const version of [null, '0.153', '0.153.0-alpha.1', '00.153.0', '0.153.0 ', '9007199254740992.0.0']) {
    const built = fixture()
    const catalog = JSON.parse(fs.readFileSync(built.modelCatalogPath, 'utf8'))
    catalog.models[0].minimal_client_version = version
    fs.writeFileSync(built.modelCatalogPath, JSON.stringify(catalog))
    assert.throws(
      () => readMissionHostConfig('mission.rh', built.overrides),
      /must declare a valid minimal_client_version/,
    )
  }
})

test('config rejects unknown multi-agent semantics before starting Codex', () => {
  const built = fixture()
  const catalog = JSON.parse(fs.readFileSync(built.modelCatalogPath, 'utf8')) as {
    models: Array<Record<string, unknown>>
  }
  catalog.models[0]!.multi_agent_version = 'future-unknown'
  fs.writeFileSync(built.modelCatalogPath, JSON.stringify(catalog))
  assert.throws(
    () => readMissionHostConfig('mission.rh', built.overrides),
    /exact selected model\/effort policy/,
  )
})

test('config refuses Ultra catalogs that would trigger native effort fallback', () => {
  for (const defect of ['missing', 'ultra', 'none', 'minimal', 'persistent', 'unknown', 'unsupported', 'ultra_only'] as const) {
    const built = fixture()
    const catalog = JSON.parse(fs.readFileSync(built.modelCatalogPath, 'utf8'))
    const model = catalog.models[0]
    if (defect === 'missing') delete model.multi_agent_reasoning_effort
    else if (defect === 'unsupported') model.supported_reasoning_levels = model.supported_reasoning_levels.filter(
      (level: { effort: string }) => level.effort !== model.multi_agent_reasoning_effort)
    else if (defect === 'ultra_only') {
      model.supported_reasoning_levels = [{ effort: 'ultra', description: 'Ultra only fixture' }]
      model.default_reasoning_level = 'ultra'
    } else model.multi_agent_reasoning_effort = defect
    fs.writeFileSync(built.modelCatalogPath, JSON.stringify(catalog))
    assert.throws(() => readMissionHostConfig('mission.rh', built.overrides),
      /Ultra requires an explicit supported backend reasoning effort; fallback is forbidden/, defect)
  }
})

test('config requires selected Ultra to be supported independently of its backend mapping', () => {
  const built = fixture()
  const catalog = JSON.parse(fs.readFileSync(built.modelCatalogPath, 'utf8'))
  catalog.models[0].supported_reasoning_levels = catalog.models[0].supported_reasoning_levels.filter(
    (level: { effort: string }) => level.effort !== 'ultra')
  fs.writeFileSync(built.modelCatalogPath, JSON.stringify(catalog))
  assert.throws(() => readMissionHostConfig('mission.rh', built.overrides), /exact selected model\/effort policy/)
})

test('config validates model-facing owner structure directly', () => {
  const built = fixture()
  const projection = modelProjection()
  delete projection.root_tool
  fs.writeFileSync(built.projectionPath, JSON.stringify(projection))
  assert.throws(() => readMissionHostConfig('mission.rh', built.overrides), /wrong closed shape/)
})

test('config rejects a top-level oneOf or model-authored schema version at the front door', () => {
  const built = fixture()
  const projection = modelProjection()
  const rootTool = projection.root_tool as Record<string, unknown>
  const rootProjection = rootTool.model_projection as Record<string, unknown>
  const inputSchema = rootProjection.input_schema as Record<string, unknown>
  inputSchema.oneOf = []
  fs.writeFileSync(built.projectionPath, JSON.stringify(projection))
  assert.throws(() => readMissionHostConfig('mission.rh', built.overrides), /compact command grammar/)

  const second = fixture()
  const secondProjection = modelProjection()
  const secondRootTool = secondProjection.root_tool as Record<string, unknown>
  const secondRootProjection = secondRootTool.model_projection as Record<string, unknown>
  const secondInputSchema = secondRootProjection.input_schema as Record<string, unknown>
  const properties = secondInputSchema.properties as Record<string, unknown>
  properties.schema_version = { type: 'string' }
  fs.writeFileSync(second.projectionPath, JSON.stringify(secondProjection))
  assert.throws(() => readMissionHostConfig('mission.rh', second.overrides), /front-door properties/)
})

test('config rejects the obsolete six-operation model projection', () => {
  const built = fixture()
  const projection = modelProjection()
  const rootTool = projection.root_tool as Record<string, unknown>
  const rootProjection = rootTool.model_projection as Record<string, unknown>
  rootProjection.allowed_operations = [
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

test('config rejects the retired separate historical-read projection', () => {
  const built = fixture()
  const projection = modelProjection()
  projection.historical_read_tool = { name: 'rh_mission_history' }
  fs.writeFileSync(built.projectionPath, JSON.stringify(projection))
  assert.throws(() => readMissionHostConfig('mission.rh', built.overrides), /wrong closed shape/)
})

test('config requires the research-read projection and exact tool aliases', () => {
  const missingFixture = fixture()
  const missingProjection = modelProjection()
  delete missingProjection.research_read_tool
  fs.writeFileSync(missingFixture.projectionPath, JSON.stringify(missingProjection))
  assert.throws(
    () => readMissionHostConfig('mission.rh', missingFixture.overrides),
    /wrong closed shape/,
  )

  for (const [field, alias] of [
    ['name', 'rh_mission_history'],
    ['page_tool_name', 'rh_mission_page'],
  ]) {
    const built = fixture()
    const projection = modelProjection()
    const tool = projection.research_read_tool as Record<string, unknown>
    tool[field] = alias
    fs.writeFileSync(built.projectionPath, JSON.stringify(projection))
    assert.throws(
      () => readMissionHostConfig('mission.rh', built.overrides),
      /tool names differ/,
      field,
    )
  }
})

test('config rejects read-grant fields in the default shared-research projection', () => {
  for (const [field, value] of [
    ['grant_tool_name', 'rh_mission_research_read_grant'],
    ['grant_input_schema', closedSchema({ child_thread_id: { type: 'string', minLength: 1 } })],
  ] as const) {
    const built = fixture()
    const projection = modelProjection()
    const tool = projection.research_read_tool as Record<string, unknown>
    tool[field] = value
    fs.writeFileSync(built.projectionPath, JSON.stringify(projection))
    assert.throws(
      () => readMissionHostConfig('mission.rh', built.overrides),
      /research-read-tool projection has the wrong closed shape/,
      field,
    )
  }
})

test('config rejects research-read request and selection authority drift', () => {
  const cases: Array<{
    label: string
    alter: (branches: Array<Record<string, unknown>>) => void
    error: RegExp
  }> = [
    {
      label: 'write mode cannot join the research-read interface',
      alter: (branches) => { branches.push(closedSchema({ mode: { const: 'submit' } })) },
      error: /research-read modes differ/,
    },
    {
      label: 'private cursor custody cannot be model authored',
      alter: (branches) => {
        const properties = branches[1].properties as Record<string, unknown>
        properties.research_query_context = { type: 'object' }
      },
      error: /research-read retrieval request properties.*wrong closed shape/,
    },
    {
      label: 'retrieval selection remains required',
      alter: (branches) => { branches[1].required = ['mode'] },
      error: /research-read retrieval request differs/,
    },
    {
      label: 'usage topics preserve the declared discovery surface',
      alter: (branches) => {
        const properties = branches[0].properties as Record<string, Record<string, unknown>>
        const items = properties.topics.items as Record<string, unknown>
        items.enum = ['reads', 'sources']
      },
      error: /research-read usage topics/,
    },
    {
      label: 'selected Context reading cannot disappear from shared research',
      alter: (branches) => {
        const properties = branches[1].properties as Record<string, Record<string, unknown>>
        const selections = properties.selection.oneOf as Array<Record<string, unknown>>
        selections.pop()
      },
      error: /research-read selection modes differ/,
    },
    {
      label: 'root-only checkpoint discovery cannot enter a research selection',
      alter: (branches) => {
        const properties = branches[1].properties as Record<string, Record<string, unknown>>
        const selections = properties.selection.oneOf as Array<Record<string, unknown>>
        const readProperties = selections[0].properties as Record<string, Record<string, unknown>>
        readProperties.mode.const = 'checkpoint'
      },
      error: /research-read selection modes differ/,
    },
    {
      label: 'owner selection branches remain closed',
      alter: (branches) => {
        const properties = branches[1].properties as Record<string, Record<string, unknown>>
        const selections = properties.selection.oneOf as Array<Record<string, unknown>>
        selections[0].additionalProperties = true
      },
      error: /research-read selection must retain closed/,
    },
  ]
  for (const item of cases) {
    const built = fixture()
    const projection = modelProjection()
    const tool = projection.research_read_tool as Record<string, unknown>
    const schema = tool.request_schema as Record<string, unknown>
    item.alter(schema.oneOf as Array<Record<string, unknown>>)
    fs.writeFileSync(built.projectionPath, JSON.stringify(projection))
    assert.throws(() => readMissionHostConfig('mission.rh', built.overrides), item.error, item.label)
  }
})

test('config rejects Candidate A1 review tool or owner schema drift', () => {
  const toolFixture = fixture()
  const toolProjection = modelProjection()
  const reviewTool = toolProjection.candidate_a1_review_tool as Record<string, unknown>
  reviewTool.page_tool_name = 'rh_mission_page'
  fs.writeFileSync(toolFixture.projectionPath, JSON.stringify(toolProjection))
  assert.throws(() => readMissionHostConfig('mission.rh', toolFixture.overrides), /tool names differ/)

  const grantFixture = fixture()
  const grantProjection = modelProjection()
  const grantTool = grantProjection.candidate_a1_review_tool as Record<string, unknown>
  const grantSchema = grantTool.grant_input_schema as Record<string, unknown>
  const grantProperties = grantSchema.properties as Record<string, unknown>
  delete grantProperties.candidate_ref
  fs.writeFileSync(grantFixture.projectionPath, JSON.stringify(grantProjection))
  assert.throws(
    () => readMissionHostConfig('mission.rh', grantFixture.overrides),
    /grant input schema properties has the wrong closed shape/,
  )

  const requestFixture = fixture()
  const requestProjection = modelProjection()
  const requestTool = requestProjection.candidate_a1_review_tool as Record<string, unknown>
  const requestSchema = requestTool.request_schema as Record<string, unknown>
  const branches = requestSchema.oneOf as Array<Record<string, unknown>>
  const submit = branches[2]!
  const submitProperties = submit.properties as Record<string, unknown>
  const disposition = submitProperties.disposition as Record<string, unknown>
  disposition.enum = ['invalidated']
  fs.writeFileSync(requestFixture.projectionPath, JSON.stringify(requestProjection))
  assert.throws(
    () => readMissionHostConfig('mission.rh', requestFixture.overrides),
    /disposition schema differs from the pinned owner contract/,
  )
})

test('config rejects closeout or Admission projection drift', () => {
  const ordinaryAuthorityFixture = fixture()
  const ordinaryAuthorityProjection = modelProjection()
  const ordinaryRoot = ordinaryAuthorityProjection.root_tool as Record<string, unknown>
  const ordinaryModel = ordinaryRoot.model_projection as Record<string, unknown>
  const ordinaryUsage = ordinaryModel.usage as Record<string, unknown>
  const ordinaryGuides = ordinaryUsage.operation_guides as Record<string, Record<string, unknown>>
  const ordinaryStrategy = ordinaryGuides.record_strategy
  const ordinaryInput = ordinaryStrategy.input_schema as Record<string, unknown>
  const ordinaryProperties = ordinaryInput.properties as Record<string, Record<string, unknown>>
  ordinaryProperties.mission_continuation.enum = ['continue', 'closeout']
  fs.writeFileSync(
    ordinaryAuthorityFixture.projectionPath,
    JSON.stringify(ordinaryAuthorityProjection),
  )
  assert.throws(
    () => readMissionHostConfig('mission.rh', ordinaryAuthorityFixture.overrides),
    /Strategy continuation schema differs from the pinned owner contract/,
  )

  const closeoutAuthorityFixture = fixture()
  const closeoutAuthorityProjection = modelProjection()
  const closeoutAuthorityRoot = closeoutAuthorityProjection.closeout_root_tool as Record<string, unknown>
  const closeoutAuthorityModel = closeoutAuthorityRoot.model_projection as Record<string, unknown>
  const closeoutAuthorityUsage = closeoutAuthorityModel.usage as Record<string, unknown>
  const closeoutAuthorityGuides = closeoutAuthorityUsage.operation_guides as Record<string, Record<string, unknown>>
  const closeoutAuthorityStrategy = closeoutAuthorityGuides.record_strategy
  const closeoutAuthorityExamples = closeoutAuthorityStrategy.examples as Array<Record<string, unknown>>
  const closeoutAuthorityCall = closeoutAuthorityExamples[0]!.call as Record<string, unknown>
  const closeoutAuthorityInput = closeoutAuthorityCall.input as Record<string, unknown>
  closeoutAuthorityInput.mission_continuation = 'continue'
  fs.writeFileSync(
    closeoutAuthorityFixture.projectionPath,
    JSON.stringify(closeoutAuthorityProjection),
  )
  assert.throws(
    () => readMissionHostConfig('mission.rh', closeoutAuthorityFixture.overrides),
    /Strategy examples grant the wrong continuation authority/,
  )

  const closeoutFixture = fixture()
  const closeoutProjection = modelProjection()
  const closeoutTool = closeoutProjection.closeout_root_tool as Record<string, unknown>
  const closeoutModel = closeoutTool.model_projection as Record<string, unknown>
  closeoutModel.allowed_operations = ['record_strategy']
  fs.writeFileSync(closeoutFixture.projectionPath, JSON.stringify(closeoutProjection))
  assert.throws(
    () => readMissionHostConfig('mission.rh', closeoutFixture.overrides),
    /pinned owner contract/,
  )

  const admissionFixture = fixture()
  const admissionProjectionValue = modelProjection()
  const admissionTool = admissionProjectionValue.admission_tool as Record<string, unknown>
  admissionTool.grant_tool_name = 'rh_mission_a1_review_grant'
  fs.writeFileSync(admissionFixture.projectionPath, JSON.stringify(admissionProjectionValue))
  assert.throws(
    () => readMissionHostConfig('mission.rh', admissionFixture.overrides),
    /tool names differ/,
  )

  const swappedFixture = fixture()
  const swappedProjection = modelProjection()
  const swappedTool = swappedProjection.admission_tool as Record<string, unknown>
  swappedTool.case_input_schema = swappedTool.participant_case_input_schema
  fs.writeFileSync(swappedFixture.projectionPath, JSON.stringify(swappedProjection))
  assert.throws(
    () => readMissionHostConfig('mission.rh', swappedFixture.overrides),
    /Admission Case input schema has the wrong closed shape/,
  )

  const requestFixture = fixture()
  const requestProjection = modelProjection()
  const requestTool = requestProjection.admission_tool as Record<string, unknown>
  const requestSchema = requestTool.request_schema as Record<string, unknown>
  const decision = (requestSchema.oneOf as Array<Record<string, unknown>>)[3]!
  const properties = decision.properties as Record<string, unknown>
  const disposition = properties.disposition as Record<string, unknown>
  disposition.const = 'reject'
  fs.writeFileSync(requestFixture.projectionPath, JSON.stringify(requestProjection))
  assert.throws(
    () => readMissionHostConfig('mission.rh', requestFixture.overrides),
    /authorize submit request differs from the pinned owner contract/,
  )

  const resolutionFixture = fixture()
  const resolutionProjection = modelProjection()
  const resolutionTool = resolutionProjection.admission_tool as Record<string, unknown>
  const resolutionSchema = resolutionTool.request_schema as Record<string, unknown>
  const review = (resolutionSchema.oneOf as Array<Record<string, unknown>>)[2]!
  const reviewProperties = review.properties as Record<string, Record<string, unknown>>
  const resolutionRow = reviewProperties.objection_resolutions!.items as Record<string, unknown>
  const rowProperties = resolutionRow.properties as Record<string, Record<string, unknown>>
  rowProperties.cited_basis!.minItems = 0
  fs.writeFileSync(resolutionFixture.projectionPath, JSON.stringify(resolutionProjection))
  assert.throws(
    () => readMissionHostConfig('mission.rh', resolutionFixture.overrides),
    /objection resolution cited basis/,
  )

  const reconstructionFixture = fixture()
  const reconstructionProjection = modelProjection()
  const reconstructionTool = reconstructionProjection.admission_tool as Record<string, unknown>
  const reconstructionBranches = (reconstructionTool.request_schema as {
    oneOf: Array<{ properties: Record<string, Record<string, unknown>> }>
  }).oneOf
  reconstructionBranches[2]!.properties.reconstruction!.required = ['hypotheses', 'conclusion']
  fs.writeFileSync(reconstructionFixture.projectionPath, JSON.stringify(reconstructionProjection))
  assert.throws(
    () => readMissionHostConfig('mission.rh', reconstructionFixture.overrides),
    /Admission reconstruction schema/,
  )

  const rejectFixture = fixture()
  const rejectProjection = modelProjection()
  const rejectTool = rejectProjection.admission_tool as Record<string, unknown>
  const rejectSchema = rejectTool.request_schema as Record<string, unknown>
  const rejectDecision = (rejectSchema.oneOf as Array<Record<string, unknown>>)[4]!
  const rejectProperties = rejectDecision.properties as Record<string, unknown>
  const objections = rejectProperties.objections as Record<string, unknown>
  objections.minItems = 0
  fs.writeFileSync(rejectFixture.projectionPath, JSON.stringify(rejectProjection))
  assert.throws(
    () => readMissionHostConfig('mission.rh', rejectFixture.overrides),
    /reject objections schema/,
  )
})

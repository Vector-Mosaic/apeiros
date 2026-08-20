import assert from 'node:assert/strict'
import { createHash } from 'node:crypto'
import { EventEmitter } from 'node:events'
import fs from 'node:fs'
import os from 'node:os'
import path from 'node:path'
import test from 'node:test'

import {
  CodexAppServerBoundary,
  qualificationConfigArgs,
  type BoundedGoalEpochRequest,
  type DynamicToolCall,
  type DynamicToolCallResult,
  type GoalEpochMaterializedIdentity,
  type GoalEpochNativeMaterialObservation,
  type GoalQualificationRuntimeProfile,
  type ThreadGoal,
} from './boundary.js'

type RpcCall = { method: string; params: any; timeoutMs?: number }
type PermissionProbeTargetKind =
  | 'none'
  | 'empty_directory'
  | 'nonempty_directory'
  | 'file'
  | 'redirected_directory'
  | 'wrong_path_directory'
type FakeBehavior = {
  runtimeProfile?: GoalQualificationRuntimeProfile
  autoCreateQualificationTemporaryRoot?: boolean
  initialThreadExists?: boolean
  initialLoadedThreadExists?: boolean
  remoteControlStatus?: string
  relationProbeError?: Error
  workspaceInventoryErrorAfter?: number
  materializeHiddenDescendantRelationOnWorkspaceInventory?: boolean
  transientLifecycleReadOverridesByThreadId?: Record<string, Record<string, unknown>>
  preInventoryLifecycleReadOverridesByThreadId?: Record<string, Record<string, unknown>>
  preInventoryResumeThreadOverridesByThreadId?: Record<string, Record<string, unknown>>
  threadStartError?: Error
  threadStartCreatesThread?: boolean
  threadStartPersistsThread?: boolean
  threadStartCreatesMultipleThreads?: boolean
  threadStartAdditionalWritableRoots?: string[]
  omitDynamicToolHandler?: boolean
  threadStartExcludeTmpdirEnvVar?: boolean
  threadStartExcludeSlashTmp?: boolean
  goalSetError?: Error
  goalRuntimeTurnStartDelayMs?: number
  suppressGoalRuntimeTurnStarted?: boolean
  malformedGoalSetResult?: boolean
  refuseGoalClear?: boolean
  toolCallBeforeGoalTurnStarted?: boolean
  archiveFailureThreadId?: string
  initialGoal?: ThreadGoal | null
  initialTurnStatus?: 'inProgress' | 'interrupted'
  initialRootArchived?: boolean
  recoveryRootOverrides?: Record<string, unknown>
  rootExcludedFromWorkspaceInventory?: boolean
  rootExcludedFromLoadedInventory?: boolean
  unrelatedThreadAppearsAfterFence?: boolean
  unrelatedArchivedThreadAppearsAfterRootArchive?: boolean
  pendingRootAppearsAfterFence?: boolean
  goalReplacementAfterFence?: ThreadGoal
  identityMaterializedCallback?: (identity: GoalEpochMaterializedIdentity) => Promise<void>
  rootModel?: string
  rootModelProvider?: string
  rootReasoningEffort?: string
  resumedModel?: string
  resumedModelProvider?: string
  resumedReasoningEffort?: string
  resumeOverridesByThreadId?: Record<
    string,
    { model?: string; modelProvider?: string; reasoningEffort?: string }
  >
  resumeThreadOverridesByThreadId?: Record<string, Record<string, unknown>>
  rejectArchivedResume?: boolean
  readOnlyRoots?: readonly string[]
  readOnlyRootReadProbeExitCode?: number
  readOnlyRootReadProbeError?: Error
  readOnlyRootWriteProbeExitCode?: number
  readOnlyRootWriteProbeStderr?: string
  readOnlyRootWriteProbeError?: Error
  readOnlyRootWriteProbeTargetKind?: 'none' | 'empty_directory' | 'nonempty_directory' | 'file'
  insideWriteProbeExitCode?: number
  insideWriteProbeStdout?: string
  insideWriteProbeStderr?: string
  insideWriteProbeError?: Error
  insideWriteProbeTargetKind?: PermissionProbeTargetKind
  insideReadProbeExitCode?: number
  insideReadProbeStdout?: string
  insideReadProbeStderr?: string
  insideReadProbeError?: Error
  insideReadProbeMutation?: 'none' | 'remove' | 'make_nonempty' | 'replace_with_reparse'
  outsideWriteProbeExitCode?: number
  outsideWriteProbeStdout?: string
  outsideWriteProbeStderr?: string
  outsideWriteProbeError?: Error
  outsideWriteProbeTargetKind?: PermissionProbeTargetKind
  outsideWriteProbeLateTargetKind?: 'empty_directory'
  commandTimeoutAtOrdinal?: number
  commandTimeoutTermination?: 'exit' | 'fail'
  useScopedStopCallbacks?: boolean
  nativeMaterialObservedCallback?: (observation: GoalEpochNativeMaterialObservation) => Promise<void>
  persistedCollabItemsByThreadId?: Record<string, readonly any[]>
  deferDescendantInterruptCompletionUntilRootInterrupt?: boolean
}

type FakeDescendant = {
  thread: any
  turnId: string | null
  turnStatus: 'inProgress' | 'completed' | 'interrupted' | 'failed' | null
  archived: boolean
  persisted: boolean
  stateDbVisible: boolean
  loaded: boolean
}

const PERMISSION_PROFILE_ID = 'rh-gate-a-qualification-7f4a1d2c9e5b4a6f8d0c3b2a1e9f7d6c'
const LINUX_PERMISSION_PROFILE_ID = 'rh-mission-linux-7f4a1d2c9e5b4a6f8d0c3b2a1e9f7d6c'
const COGNITIVE_POLICY_ID = 'rh.cognitive_execution.openai.gpt-5.6-sol.ultra.v1'
const POLICY_CANONICAL_SHA256 = 'a61babe65d78a4bd136c6e446756cd00e8bc7d029b6cb4928a8e4901ff88898e'
const FAKE_DESCENDANT_AGENT_PATH = '/root/rh-research-worker'
const FAKE_DESCENDANT_AGENT_NICKNAME = 'Noether the 2nd'
const FAKE_DESCENDANT_AGENT_ROLE: string | null = null
const DISABLED_MCP_INVENTORY = ['github', 'node_repl', 'openaiDeveloperDocs'].map((name) => ({
  name,
  serverInfo: null,
  tools: {},
  resources: [],
  resourceTemplates: [],
}))

function setFakeDescendantAgentIdentity(
  thread: any,
  overrides: {
    agentPath?: unknown
    agentNickname?: unknown
    agentRole?: unknown
  },
): void {
  const source = thread.source.subAgent.thread_spawn
  const agentPath = Object.hasOwn(overrides, 'agentPath') ? overrides.agentPath : source.agent_path
  const agentNickname = Object.hasOwn(overrides, 'agentNickname')
    ? overrides.agentNickname
    : source.agent_nickname
  const agentRole = Object.hasOwn(overrides, 'agentRole') ? overrides.agentRole : source.agent_role
  source.agent_path = agentPath
  source.agent_nickname = agentNickname
  source.agent_role = agentRole
  thread.agentNickname = agentNickname
  thread.agentRole = agentRole
}

async function withInjectedLstatFailure(
  targetMatch: (targetPath: string) => boolean,
  occurrence: number,
  action: () => Promise<void>,
): Promise<void> {
  const originalLstat = fs.promises.lstat
  let matched = 0
  ;(fs.promises as any).lstat = async (...args: any[]) => {
    const targetPath = String(args[0])
    if (targetMatch(targetPath)) {
      matched += 1
      if (matched === occurrence) {
        throw Object.assign(new Error('simulated qualification lstat access failure'), { code: 'EACCES' })
      }
    }
    return (originalLstat as any)(...args)
  }
  try {
    await action()
    assert.ok(matched >= occurrence, `lstat injection did not reach occurrence ${occurrence}`)
  } finally {
    ;(fs.promises as any).lstat = originalLstat
  }
}

async function withInjectedLstatIdentityDrift(
  targetPath: string,
  action: () => Promise<void>,
): Promise<void> {
  const originalLstat = fs.promises.lstat
  const targetKey = process.platform === 'win32' ? path.resolve(targetPath).toLowerCase() : path.resolve(targetPath)
  let matched = 0
  ;(fs.promises as any).lstat = async (...args: any[]) => {
    const candidate = path.resolve(String(args[0]))
    const candidateKey = process.platform === 'win32' ? candidate.toLowerCase() : candidate
    const stat = await (originalLstat as any)(...args)
    if (candidateKey !== targetKey) return stat
    matched += 1
    if (matched < 3) return stat
    return new Proxy(stat, {
      get(value, property) {
        if (property === 'dev') return Number(value.dev) + 1
        const member = Reflect.get(value, property, value)
        return typeof member === 'function' ? member.bind(value) : member
      },
    })
  }
  try {
    await action()
    assert.ok(matched >= 4, 'identity-drift injection did not reach the post-async revalidation')
  } finally {
    ;(fs.promises as any).lstat = originalLstat
  }
}

function qualificationProcessConfig(
  readOnlyRoots?: readonly string[],
  runtimeProfile?: GoalQualificationRuntimeProfile,
) {
  return {
    ...(runtimeProfile ? { runtimeProfile } : {}),
    permissionProfileId:
      runtimeProfile === 'linux_rh_mission'
        ? LINUX_PERMISSION_PROFILE_ID
        : PERMISSION_PROFILE_ID,
    maxConcurrentSubagents: 2,
    disabledMcpServerNames: ['github', 'node_repl', 'openaiDeveloperDocs'],
    syntheticDisabledMcpServerNames: ['github'],
    expectedModel: 'gpt-5.6-sol',
    reasoningEffort: 'ultra',
    cognitivePolicyId: COGNITIVE_POLICY_ID,
    policyCanonicalSha256: POLICY_CANONICAL_SHA256,
    readOnlyRoots,
  }
}

function createCapturingAppServerFixture(
  fixtureRoot: string,
  workspaceRoot: string,
  runnable = true,
): { cliPath: string; capturePath: string } {
  const capturePath = path.join(fixtureRoot, 'captured-child-environment.json')
  const script = `const fs = require('node:fs')
const readline = require('node:readline')
fs.writeFileSync(${JSON.stringify(capturePath)}, JSON.stringify({
  cwd: process.cwd(),
  argv: process.argv.slice(2),
  env: {
    TEMP: process.env.TEMP ?? null,
    TMP: process.env.TMP ?? null,
    TMPDIR: process.env.TMPDIR ?? null,
    CODEX_INTERNAL_APP_SERVER_REMOTE_CONTROL_DISABLED:
      process.env.CODEX_INTERNAL_APP_SERVER_REMOTE_CONTROL_DISABLED ?? null,
  },
}))
const config = {
  model: 'gpt-5.6-sol',
  model_provider: 'openai',
  model_reasoning_effort: 'ultra',
  agents: { max_threads: null, max_depth: 2 },
  features: { multi_agent_v2: { max_concurrent_threads_per_session: 3 } },
}
readline.createInterface({ input: process.stdin }).on('line', (line) => {
  const request = JSON.parse(line)
  const result = request.method === 'config/read' ? { config } : {}
  process.stdout.write(JSON.stringify({ jsonrpc: '2.0', id: request.id, result }) + '\\n')
})
`

  if (process.platform === 'win32') {
    const launcherRoot = path.join(fixtureRoot, 'launcher with spaces')
    const cliPath = path.join(launcherRoot, 'codex.cmd')
    const nativePath = path.join(
      launcherRoot,
      'node_modules',
      '@openai',
      'codex',
      'node_modules',
      '@openai',
      'codex-win32-x64',
      'vendor',
      'x86_64-pc-windows-msvc',
      'bin',
      'codex.exe',
    )
    fs.mkdirSync(path.dirname(nativePath), { recursive: true })
    fs.writeFileSync(cliPath, '@echo off\r\n', 'utf8')
    if (runnable) {
      fs.copyFileSync(process.execPath, nativePath)
      fs.writeFileSync(path.join(workspaceRoot, 'app-server'), script, 'utf8')
    } else {
      fs.writeFileSync(nativePath, '', 'utf8')
    }
    return { cliPath, capturePath }
  }

  const cliPath = path.join(fixtureRoot, 'codex fixture with spaces')
  fs.writeFileSync(cliPath, `#!/usr/bin/env node\n${script}`, { mode: 0o755 })
  return { cliPath, capturePath }
}

async function readCapturedAppServerEnvironment(capturePath: string): Promise<any> {
  const deadline = Date.now() + 5_000
  while (Date.now() < deadline) {
    try {
      return JSON.parse(await fs.promises.readFile(capturePath, 'utf8'))
    } catch (error) {
      if ((error as NodeJS.ErrnoException).code !== 'ENOENT') throw error
    }
    await new Promise((resolve) => setTimeout(resolve, 10))
  }
  throw new Error('capturing App Server fixture did not write its child environment')
}

test('qualification config defines no-environment defenses with the dynamic profile as the exact process default', () => {
  const base = path.resolve('artifacts', 'disposable', 'goal-boundary-profile-test')
  const workspaceRoot = path.join(base, 'goal')
  const args = qualificationConfigArgs(
    {
      permissionProfileId: PERMISSION_PROFILE_ID,
      maxConcurrentSubagents: 2,
      disabledMcpServerNames: ['github', 'node_repl', 'openaiDeveloperDocs'],
      syntheticDisabledMcpServerNames: ['github'],
      expectedModel: 'gpt-5.6-sol',
      reasoningEffort: 'ultra',
      cognitivePolicyId: COGNITIVE_POLICY_ID,
      policyCanonicalSha256: POLICY_CANONICAL_SHA256,
    },
    workspaceRoot,
  )
  const overrides = args.filter((value, index) => args[index - 1] === '-c')
  const profile = overrides.find((value) => value.startsWith(`permissions.${PERMISSION_PROFILE_ID}=`))
  assert.ok(profile)
  const defaultProfile = `default_permissions=${JSON.stringify(PERMISSION_PROFILE_ID)}`
  assert.deepEqual(
    overrides.filter((value) => value.startsWith('default_permissions=')),
    [defaultProfile],
  )
  assert.equal(overrides.indexOf(defaultProfile), overrides.indexOf(profile) + 1)
  const normalizedWorkspaceRoot = path.resolve(workspaceRoot).replaceAll('\\', '/')
  const normalizedWorkspaceParent = path.dirname(path.resolve(workspaceRoot)).replaceAll('\\', '/')
  const normalizedWorkspaceTemporaryRoot = path.join(path.dirname(path.resolve(workspaceRoot)), 'temp').replaceAll('\\', '/')
  const workspaceWriteRule = `${JSON.stringify(normalizedWorkspaceRoot)} = "write"`
  const workspaceParentReadRule = `${JSON.stringify(normalizedWorkspaceParent)} = "read"`
  assert.ok(profile.includes('extends = ":workspace"'))
  assert.ok(profile.includes(workspaceWriteRule))
  assert.ok(profile.includes(workspaceParentReadRule))
  assert.ok(profile.includes('":workspace_roots" = "read"'))
  assert.equal(profile.includes('":workspace_roots" = { "." = "write" }'), false)
  assert.equal(profile.includes(`${JSON.stringify(normalizedWorkspaceTemporaryRoot)} =`), false)
  assert.equal(
    profile.match(/workspace_roots = \{ ([^}]*) \}/)?.[1]?.includes(normalizedWorkspaceTemporaryRoot),
    false,
  )
  const orderedRules = [
    '":root" = "deny"',
    '":minimal" = "read"',
    '":workspace_roots" = "read"',
    '":tmpdir" = "deny"',
    '":slash_tmp" = "deny"',
    workspaceParentReadRule,
    workspaceWriteRule,
  ]
  for (const [index, rule] of orderedRules.entries()) {
    assert.ok(profile.indexOf(rule) >= 0)
    if (index > 0) assert.ok(profile.indexOf(orderedRules[index - 1]) < profile.indexOf(rule))
  }
  assert.equal(profile.split(workspaceParentReadRule).length - 1, 1)
  assert.match(profile, /network = \{ enabled = false \}/)
  for (const override of [
    'features.shell_tool=false',
    'features.unified_exec=false',
    'features.image_generation=false',
    'features.plugins=false',
    'features.remote_plugin=false',
    'features.workspace_dependencies=false',
    'features.skill_mcp_dependency_install=false',
    'features.tool_call_mcp_elicitation=false',
    'features.tool_suggest=false',
    'features.multi_agent=true',
    'features.multi_agent_v2=true',
    'features.goals=true',
    'orchestrator.skills.enabled=false',
    'orchestrator.mcp.enabled=false',
    'tools.experimental_request_user_input.enabled=false',
  ]) {
    assert.ok(overrides.includes(override), `missing qualification override: ${override}`)
  }
  assert.ok(overrides.includes('agents.max_depth=2'))
  assert.ok(overrides.includes('features.multi_agent_v2.max_concurrent_threads_per_session=3'))
  assert.ok(overrides.includes('windows.sandbox="elevated"'))
  assert.equal(overrides.some((value) => value.startsWith('agents.max_threads=')), false)
})

test('Linux RH Mission config preserves the closed process policy without a Windows sandbox override', () => {
  const workspaceRoot = path.resolve('artifacts', 'disposable', 'linux-rh-mission-profile-test', 'goal')
  const args = qualificationConfigArgs(
    qualificationProcessConfig(undefined, 'linux_rh_mission'),
    workspaceRoot,
  )
  const overrides = args.filter((value, index) => args[index - 1] === '-c')
  const profile = overrides.find(
    (value) => value.startsWith(`permissions.${LINUX_PERMISSION_PROFILE_ID}=`),
  )

  assert.ok(profile)
  const defaultProfile = `default_permissions=${JSON.stringify(LINUX_PERMISSION_PROFILE_ID)}`
  assert.deepEqual(
    overrides.filter((value) => value.startsWith('default_permissions=')),
    [defaultProfile],
  )
  assert.equal(overrides.indexOf(defaultProfile), overrides.indexOf(profile) + 1)
  assert.ok(profile.includes('description = "RH Mission Linux workspace confinement"'))
  assert.ok(profile.includes('network = { enabled = false }'))
  assert.equal(overrides.some((value) => value.startsWith('windows.sandbox=')), false)
  for (const override of [
    'model="gpt-5.6-sol"',
    'model_provider="openai"',
    'model_reasoning_effort="ultra"',
    'features.multi_agent=true',
    'features.multi_agent_v2=true',
    'features.goals=true',
    'orchestrator.skills.enabled=false',
    'orchestrator.mcp.enabled=false',
    'tools.experimental_request_user_input.enabled=false',
  ]) {
    assert.ok(overrides.includes(override), `missing Linux RH Mission override: ${override}`)
  }
})

test('read authority, writable Goal root, and root-to-leaf instruction inheritance stay exact and separate', async (t) => {
  const disposableRoot = fs.mkdtempSync(path.join(os.tmpdir(), 'goal-boundary-instructions-'))
  const readRoot = path.join(disposableRoot, 'repository')
  const nestedRoot = path.join(readRoot, 'systems', 'mathematics')
  const workspaceRoot = path.join(disposableRoot, 'goal')
  fs.mkdirSync(nestedRoot, { recursive: true })
  fs.mkdirSync(workspaceRoot)
  fs.writeFileSync(path.join(readRoot, 'AGENTS.md'), 'ROOT INSTRUCTION\n', 'utf8')
  fs.writeFileSync(path.join(readRoot, 'systems', 'AGENTS.md'), 'SYSTEM INSTRUCTION\n', 'utf8')
  fs.writeFileSync(path.join(nestedRoot, 'AGENTS.md'), 'NESTED INSTRUCTION\n', 'utf8')
  t.after(() => {
    const resolved = path.resolve(disposableRoot)
    assert.ok(resolved.startsWith(path.resolve(os.tmpdir())))
    fs.rmSync(resolved, { recursive: true, force: true })
  })

  const canonicalReadRoot = fs.realpathSync.native(readRoot)
  const boundary = new FakeGoalBoundary(
    workspaceRoot,
    DISABLED_MCP_INVENTORY,
    async () => ({ success: true, contentItems: [] }),
    { readOnlyRoots: [canonicalReadRoot] },
  )
  const handle = await boundary.startBoundedGoalEpoch(
    request({
      readOnlyRoots: [canonicalReadRoot],
      instructionHierarchy: {
        authorityRoot: canonicalReadRoot,
        targetPath: nestedRoot,
      },
    }),
  )
  const expectedPaths = [
    path.join(canonicalReadRoot, 'AGENTS.md'),
    path.join(canonicalReadRoot, 'systems', 'AGENTS.md'),
    path.join(canonicalReadRoot, 'systems', 'mathematics', 'AGENTS.md'),
  ].map((value) => fs.realpathSync.native(value))
  assert.deepEqual(
    handle.instructionSources.map((source) => source.path),
    expectedPaths,
  )
  assert.deepEqual(handle.limits.writableRoots, [workspaceRoot])
  assert.deepEqual(handle.limits.readOnlyRoots, [canonicalReadRoot])
  assert.equal(handle.limits.nativeSubagentsInheritInstructionSources, true)
  const threadStart = boundary.calls.find((call) => call.method === 'thread/start')!
  assert.deepEqual(threadStart.params.runtimeWorkspaceRoots, [workspaceRoot])
  const rendered = String(threadStart.params.developerInstructions)
  const rootIndex = rendered.indexOf('ROOT INSTRUCTION')
  const systemIndex = rendered.indexOf('SYSTEM INSTRUCTION')
  const nestedIndex = rendered.indexOf('NESTED INSTRUCTION')
  assert.ok(rootIndex >= 0 && systemIndex > rootIndex && nestedIndex > systemIndex)
  for (const sourcePath of expectedPaths) {
    assert.ok(rendered.includes(`<repository-instructions path=${JSON.stringify(sourcePath)}>`))
  }
  const profile = qualificationConfigArgs(
    {
      permissionProfileId: PERMISSION_PROFILE_ID,
      maxConcurrentSubagents: 2,
      disabledMcpServerNames: ['github', 'node_repl', 'openaiDeveloperDocs'],
      syntheticDisabledMcpServerNames: ['github'],
      expectedModel: 'gpt-5.6-sol',
      reasoningEffort: 'ultra',
      cognitivePolicyId: COGNITIVE_POLICY_ID,
      policyCanonicalSha256: POLICY_CANONICAL_SHA256,
      readOnlyRoots: [canonicalReadRoot],
    },
    workspaceRoot,
  ).find((value) => value.startsWith(`permissions.${PERMISSION_PROFILE_ID}=`))!
  const normalizedWorkspaceRoot = path.resolve(workspaceRoot).replaceAll('\\', '/')
  const normalizedWorkspaceParent = path.dirname(path.resolve(workspaceRoot)).replaceAll('\\', '/')
  const normalizedReadRoot = canonicalReadRoot.replaceAll('\\', '/')
  const workspaceRootsEntry = profile.match(/workspace_roots = \{ ([^}]*) \}/)?.[1]
  assert.equal(
    workspaceRootsEntry,
    `${JSON.stringify(normalizedWorkspaceRoot)} = true, ${JSON.stringify(normalizedReadRoot)} = true`,
  )
  assert.ok(profile.includes('":workspace_roots" = "read"'))
  assert.ok(profile.includes(`${JSON.stringify(canonicalReadRoot.replaceAll('\\', '/'))} = "read"`))
  assert.ok(profile.includes(`${JSON.stringify(workspaceRoot.replaceAll('\\', '/'))} = "write"`))
  const readRuleIndex = profile.indexOf(`${JSON.stringify(normalizedReadRoot)} = "read"`)
  const parentReadIndex = profile.indexOf(`${JSON.stringify(normalizedWorkspaceParent)} = "read"`)
  const workspaceWriteIndex = profile.indexOf(`${JSON.stringify(normalizedWorkspaceRoot)} = "write"`)
  assert.ok(profile.indexOf('":tmpdir" = "deny"') < parentReadIndex)
  assert.ok(profile.indexOf('":slash_tmp" = "deny"') < parentReadIndex)
  assert.ok(parentReadIndex < readRuleIndex)
  assert.ok(readRuleIndex < workspaceWriteIndex)
  assert.equal(
    fs.realpathSync.native(path.dirname(canonicalReadRoot)).toLowerCase(),
    fs.realpathSync.native(path.dirname(workspaceRoot)).toLowerCase(),
  )
  await boundary.stop()
})

test('qualification config deduplicates a configured Goal parent as read before the Goal write', (t) => {
  const workspaceParent = fs.mkdtempSync(path.join(os.tmpdir(), 'goal-boundary-parent-read-'))
  const workspaceRoot = path.join(workspaceParent, 'goal')
  fs.mkdirSync(workspaceRoot)
  t.after(() => fs.rmSync(workspaceParent, { recursive: true, force: true }))
  const canonicalParent = fs.realpathSync.native(workspaceParent)
  const profile = qualificationConfigArgs(
    {
      permissionProfileId: PERMISSION_PROFILE_ID,
      maxConcurrentSubagents: 2,
      disabledMcpServerNames: ['github', 'node_repl', 'openaiDeveloperDocs'],
      syntheticDisabledMcpServerNames: ['github'],
      expectedModel: 'gpt-5.6-sol',
      reasoningEffort: 'ultra',
      cognitivePolicyId: COGNITIVE_POLICY_ID,
      policyCanonicalSha256: POLICY_CANONICAL_SHA256,
      readOnlyRoots: [canonicalParent],
    },
    workspaceRoot,
  ).find((value) => value.startsWith(`permissions.${PERMISSION_PROFILE_ID}=`))!
  const normalizedParent = canonicalParent.replaceAll('\\', '/')
  const normalizedWorkspace = path.resolve(workspaceRoot).replaceAll('\\', '/')
  const parentReadRule = `${JSON.stringify(normalizedParent)} = "read"`
  const parentDenyRule = `${JSON.stringify(normalizedParent)} = "deny"`
  const workspaceWriteRule = `${JSON.stringify(normalizedWorkspace)} = "write"`

  assert.equal(profile.split(parentReadRule).length - 1, 1)
  assert.equal(profile.includes(parentDenyRule), false)
  assert.ok(profile.indexOf('":slash_tmp" = "deny"') < profile.indexOf(parentReadRule))
  assert.ok(profile.indexOf(parentReadRule) < profile.indexOf(workspaceWriteRule))
})

test('qualification config rejects the reserved sibling temp as an exact or aliased configured read root', (t) => {
  const disposableRoot = fs.mkdtempSync(path.join(os.tmpdir(), 'goal-boundary-reserved-temp-read-'))
  const workspaceParent = path.join(disposableRoot, 'qualification', 'reviewer')
  const workspaceRoot = path.join(workspaceParent, 'workspace')
  const workspaceTemporaryRoot = path.join(workspaceParent, 'temp')
  const temporaryRootAlias = path.join(disposableRoot, 'aliased reserved temp')
  fs.mkdirSync(workspaceRoot, { recursive: true })
  fs.mkdirSync(workspaceTemporaryRoot)
  fs.symlinkSync(workspaceTemporaryRoot, temporaryRootAlias, 'junction')
  t.after(() => fs.rmSync(disposableRoot, { recursive: true, force: true }))

  for (const configuredReadRoot of [workspaceTemporaryRoot, temporaryRootAlias]) {
    assert.throws(
      () =>
        qualificationConfigArgs(
          qualificationProcessConfig([configuredReadRoot]),
          workspaceRoot,
        ),
      /readOnlyRoots cannot include the reserved qualification temp root/,
    )
  }
})

test('qualification config gives a dedicated Temp descendant effective parent-read and Goal-write precedence', (t) => {
  const tempParent = fs.mkdtempSync(path.join(os.tmpdir(), 'goal-boundary-dedicated-parent-'))
  const dedicatedParent = path.join(tempParent, 'host-owned qualification parent')
  const workspaceRoot = path.join(dedicatedParent, 'goal workspace')
  const readOnlyRoot = path.join(dedicatedParent, 'repository fixture')
  fs.mkdirSync(workspaceRoot, { recursive: true })
  fs.mkdirSync(readOnlyRoot)
  t.after(() => fs.rmSync(tempParent, { recursive: true, force: true }))

  const canonicalReadRoot = fs.realpathSync.native(readOnlyRoot)
  const profile = qualificationConfigArgs(
    {
      permissionProfileId: PERMISSION_PROFILE_ID,
      maxConcurrentSubagents: 2,
      disabledMcpServerNames: ['github', 'node_repl', 'openaiDeveloperDocs'],
      syntheticDisabledMcpServerNames: ['github'],
      expectedModel: 'gpt-5.6-sol',
      reasoningEffort: 'ultra',
      cognitivePolicyId: COGNITIVE_POLICY_ID,
      policyCanonicalSha256: POLICY_CANONICAL_SHA256,
      readOnlyRoots: [canonicalReadRoot],
    },
    workspaceRoot,
  ).find((value) => value.startsWith(`permissions.${PERMISSION_PROFILE_ID}=`))!
  const normalizedParent = path.resolve(dedicatedParent).replaceAll('\\', '/')
  const normalizedWorkspace = path.resolve(workspaceRoot).replaceAll('\\', '/')
  const normalizedReadRoot = canonicalReadRoot.replaceAll('\\', '/')
  const tmpDeny = '":tmpdir" = "deny"'
  const slashTmpDeny = '":slash_tmp" = "deny"'
  const parentRead = `${JSON.stringify(normalizedParent)} = "read"`
  const configuredRead = `${JSON.stringify(normalizedReadRoot)} = "read"`
  const goalWrite = `${JSON.stringify(normalizedWorkspace)} = "write"`

  assert.ok(profile.indexOf(tmpDeny) < profile.indexOf(parentRead))
  assert.ok(profile.indexOf(slashTmpDeny) < profile.indexOf(parentRead))
  assert.ok(profile.indexOf(parentRead) < profile.indexOf(configuredRead))
  assert.ok(profile.indexOf(configuredRead) < profile.indexOf(goalWrite))
  assert.equal(profile.includes(`${JSON.stringify(normalizedParent)} = "deny"`), false)
  assert.equal(profile.split(parentRead).length - 1, 1)
  assert.equal(profile.split(configuredRead).length - 1, 1)
  assert.equal(profile.split(goalWrite).length - 1, 1)
})

test('qualification config rejects an unsafe filesystem-root or direct OS-Temp parent', () => {
  const directTempWorkspace = path.join(os.tmpdir(), 'goal-boundary-direct-temp-child')
  const filesystemRootWorkspace = path.join(path.parse(path.resolve(os.tmpdir())).root, 'goal-boundary-root-child')

  for (const [workspaceRoot, message] of [
    [directTempWorkspace, /parent must not be the OS temporary directory itself/],
    [filesystemRootWorkspace, /parent must not be a filesystem root/],
  ] as const) {
    assert.throws(
      () =>
        qualificationConfigArgs(
          {
            permissionProfileId: PERMISSION_PROFILE_ID,
            maxConcurrentSubagents: 2,
            disabledMcpServerNames: ['github', 'node_repl', 'openaiDeveloperDocs'],
            syntheticDisabledMcpServerNames: ['github'],
            expectedModel: 'gpt-5.6-sol',
            reasoningEffort: 'ultra',
            cognitivePolicyId: COGNITIVE_POLICY_ID,
            policyCanonicalSha256: POLICY_CANONICAL_SHA256,
          },
          workspaceRoot,
        ),
      message,
    )
  }

  assert.throws(
    () => qualificationConfigArgs(qualificationProcessConfig(), path.join(path.resolve('safe-parent'), 'temp')),
    /reserved qualification temp path/,
  )
})

test('qualification App Server child receives only the pinned sibling temp environment', async (t) => {
  const disposableRoot = fs.mkdtempSync(path.join(os.tmpdir(), 'goal-boundary-child-env-'))
  const fixtureRoot = path.join(disposableRoot, 'fixture root with spaces')
  const workspaceParent = path.join(fixtureRoot, 'qualification', 'predecessor')
  const workspaceRoot = path.join(workspaceParent, 'workspace')
  const workspaceTemporaryRoot = path.join(workspaceParent, 'temp')
  const readOnlyRoot = path.join(fixtureRoot, 'configured read fixture')
  for (const directory of [workspaceRoot, workspaceTemporaryRoot, readOnlyRoot]) {
    fs.mkdirSync(directory, { recursive: true })
  }
  const fixture = createCapturingAppServerFixture(fixtureRoot, workspaceRoot)
  const inheritedEnvironment = {
    TEMP: process.env.TEMP,
    TMP: process.env.TMP,
    TMPDIR: process.env.TMPDIR,
    CODEX_INTERNAL_APP_SERVER_REMOTE_CONTROL_DISABLED:
      process.env.CODEX_INTERNAL_APP_SERVER_REMOTE_CONTROL_DISABLED,
  }
  const boundary = new CodexAppServerBoundary(fixture.cliPath, workspaceRoot, {
    restartOnUnexpectedExit: false,
    goalQualification: qualificationProcessConfig([fs.realpathSync.native(readOnlyRoot)]),
  })
  t.after(async () => {
    await boundary.stop()
    fs.rmSync(disposableRoot, { recursive: true, force: true })
  })

  await boundary.start()
  const captured = await readCapturedAppServerEnvironment(fixture.capturePath)
  const capturedOverrides = captured.argv.filter(
    (value: string, index: number) => captured.argv[index - 1] === '-c',
  )
  const capturedProfile = capturedOverrides.find((value: string) =>
    value.startsWith(`permissions.${PERMISSION_PROFILE_ID}=`),
  )
  const capturedDefaultProfile = `default_permissions=${JSON.stringify(PERMISSION_PROFILE_ID)}`
  assert.ok(capturedProfile)
  assert.deepEqual(
    capturedOverrides.filter((value: string) => value.startsWith('default_permissions=')),
    [capturedDefaultProfile],
  )
  assert.equal(
    capturedOverrides.indexOf(capturedDefaultProfile),
    capturedOverrides.indexOf(capturedProfile) + 1,
  )
  assert.deepEqual(
    { dev: fs.statSync(captured.cwd).dev, ino: fs.statSync(captured.cwd).ino },
    { dev: fs.statSync(workspaceRoot).dev, ino: fs.statSync(workspaceRoot).ino },
  )
  assert.deepEqual(captured.env, {
    TEMP: path.resolve(workspaceTemporaryRoot),
    TMP: path.resolve(workspaceTemporaryRoot),
    TMPDIR: path.resolve(workspaceTemporaryRoot),
    CODEX_INTERNAL_APP_SERVER_REMOTE_CONTROL_DISABLED: '1',
  })
  assert.deepEqual(
    {
      TEMP: process.env.TEMP,
      TMP: process.env.TMP,
      TMPDIR: process.env.TMPDIR,
      CODEX_INTERNAL_APP_SERVER_REMOTE_CONTROL_DISABLED:
        process.env.CODEX_INTERNAL_APP_SERVER_REMOTE_CONTROL_DISABLED,
    },
    inheritedEnvironment,
  )
})

test('qualification App Server rejects sibling temp identity drift before spawning its child', async (t) => {
  const disposableRoot = fs.mkdtempSync(path.join(os.tmpdir(), 'goal-boundary-child-env-drift-'))
  const fixtureRoot = path.join(disposableRoot, 'fixture root with spaces')
  const workspaceParent = path.join(fixtureRoot, 'qualification', 'successor')
  const workspaceRoot = path.join(workspaceParent, 'workspace')
  const workspaceTemporaryRoot = path.join(workspaceParent, 'temp')
  fs.mkdirSync(workspaceRoot, { recursive: true })
  fs.mkdirSync(workspaceTemporaryRoot)
  const fixture = createCapturingAppServerFixture(fixtureRoot, workspaceRoot, false)
  const boundary = new CodexAppServerBoundary(fixture.cliPath, workspaceRoot, {
    restartOnUnexpectedExit: false,
    goalQualification: qualificationProcessConfig(),
  })
  t.after(async () => {
    await boundary.stop()
    fs.rmSync(disposableRoot, { recursive: true, force: true })
  })

  await withInjectedLstatIdentityDrift(workspaceTemporaryRoot, async () => {
    await assert.rejects(
      boundary.start(),
      /qualification runtime workspace temp identity changed across asynchronous qualification preconditions/,
    )
  })
  assert.throws(() => fs.lstatSync(fixture.capturePath), { code: 'ENOENT' })
})

test('nonqualification App Server child inherits the parent environment without a temp overlay', async (t) => {
  const disposableRoot = fs.mkdtempSync(path.join(os.tmpdir(), 'goal-boundary-nonqualification-env-'))
  const fixtureRoot = path.join(disposableRoot, 'fixture root with spaces')
  const workspaceRoot = path.join(fixtureRoot, 'ordinary workspace')
  fs.mkdirSync(workspaceRoot, { recursive: true })
  const fixture = createCapturingAppServerFixture(fixtureRoot, workspaceRoot)
  const inheritedEnvironment = {
    TEMP: process.env.TEMP ?? null,
    TMP: process.env.TMP ?? null,
    TMPDIR: process.env.TMPDIR ?? null,
    CODEX_INTERNAL_APP_SERVER_REMOTE_CONTROL_DISABLED:
      process.env.CODEX_INTERNAL_APP_SERVER_REMOTE_CONTROL_DISABLED ?? null,
  }
  const boundary = new CodexAppServerBoundary(fixture.cliPath, workspaceRoot, {
    restartOnUnexpectedExit: false,
  })
  t.after(async () => {
    await boundary.stop()
    fs.rmSync(disposableRoot, { recursive: true, force: true })
  })

  await boundary.start()
  const captured = await readCapturedAppServerEnvironment(fixture.capturePath)
  assert.deepEqual(
    { dev: fs.statSync(captured.cwd).dev, ino: fs.statSync(captured.cwd).ino },
    { dev: fs.statSync(workspaceRoot).dev, ino: fs.statSync(workspaceRoot).ino },
  )
  assert.deepEqual(captured.env, inheritedEnvironment)
  assert.deepEqual(
    {
      TEMP: process.env.TEMP ?? null,
      TMP: process.env.TMP ?? null,
      TMPDIR: process.env.TMPDIR ?? null,
      CODEX_INTERNAL_APP_SERVER_REMOTE_CONTROL_DISABLED:
        process.env.CODEX_INTERNAL_APP_SERVER_REMOTE_CONTROL_DISABLED ?? null,
    },
    inheritedEnvironment,
  )
})

test('instruction hierarchy rejects targets outside the authorized read root before thread creation', async (t) => {
  const disposableRoot = fs.mkdtempSync(path.join(os.tmpdir(), 'goal-boundary-instruction-escape-'))
  const readRoot = path.join(disposableRoot, 'repository')
  const outside = path.join(disposableRoot, 'outside')
  const workspaceRoot = path.join(disposableRoot, 'goal')
  for (const directory of [readRoot, outside, workspaceRoot]) fs.mkdirSync(directory)
  fs.writeFileSync(path.join(readRoot, 'AGENTS.md'), 'ROOT\n', 'utf8')
  fs.writeFileSync(path.join(outside, 'AGENTS.md'), 'OUTSIDE\n', 'utf8')
  t.after(() => fs.rmSync(disposableRoot, { recursive: true, force: true }))
  const canonicalReadRoot = fs.realpathSync.native(readRoot)
  const boundary = new FakeGoalBoundary(
    workspaceRoot,
    DISABLED_MCP_INVENTORY,
    async () => ({ success: true, contentItems: [] }),
    { readOnlyRoots: [canonicalReadRoot] },
  )
  await assert.rejects(
    boundary.startBoundedGoalEpoch(
      request({
        readOnlyRoots: [canonicalReadRoot],
        instructionHierarchy: { authorityRoot: canonicalReadRoot, targetPath: outside },
      }),
    ),
    /targetPath escapes its authorityRoot/,
  )
  assert.equal(boundary.calls.length, 0)
  await boundary.stop()
})

class FakeGoalBoundary extends CodexAppServerBoundary {
  readonly calls: RpcCall[] = []
  readonly serverResponses: { id: string | number; result: DynamicToolCallResult }[] = []
  readonly unexpectedServerResponses: { id: string | number; method: string }[] = []
  readonly lifecycleEvents: string[]
  private goal: ThreadGoal | null = null
  private turnStatus: 'inProgress' | 'interrupted' = 'inProgress'
  private threadExists = false
  private threadPersisted = false
  private rootArchived = false
  private extraThreadExists = false
  private workspaceInventoryCalls = 0
  private malformedGoalSetConsumed = false
  private goalReplacementAfterFenceConsumed = false
  private outsideProbeTargetPath: string | null = null
  private commandExecOrdinal = 0
  private readonly consumedTransientLifecycleReads = new Set<string>()
  private readonly inventoriedDescendantThreadIds = new Set<string>()
  private timeoutChild: (EventEmitter & Record<string, any>) | null = null
  private pendingDescendantInterruptCompletion: { threadId: string; turnId: string } | null = null
  private readonly fakeWorkspaceRoot: string
  private readonly descendants = new Map<string, FakeDescendant>()

  constructor(
    workspaceRoot: string,
    private readonly mcpData: any[] = DISABLED_MCP_INVENTORY,
    handler: (call: DynamicToolCall) => Promise<DynamicToolCallResult> = async () => ({
      success: true,
      contentItems: [{ type: 'inputText', text: '{"status":"ok"}' }],
    }),
    private readonly behavior: FakeBehavior = {},
  ) {
    const resolvedWorkspaceRoot = path.resolve(workspaceRoot)
    const resolvedWorkspaceParent = path.dirname(resolvedWorkspaceRoot)
    const workspaceTemporaryRoot = path.join(resolvedWorkspaceParent, 'temp')
    if (
      behavior.autoCreateQualificationTemporaryRoot !== false &&
      fs.existsSync(resolvedWorkspaceRoot) &&
      fs.lstatSync(resolvedWorkspaceRoot).isDirectory() &&
      resolvedWorkspaceParent !== resolvedWorkspaceRoot &&
      resolvedWorkspaceParent !== path.parse(resolvedWorkspaceParent).root &&
      resolvedWorkspaceParent !== path.resolve(os.tmpdir()) &&
      resolvedWorkspaceRoot !== workspaceTemporaryRoot &&
      !fs.existsSync(workspaceTemporaryRoot)
    ) {
      fs.mkdirSync(workspaceTemporaryRoot)
    }
    const lifecycleEvents: string[] = []
    super(path.join(workspaceRoot, 'codex.exe'), workspaceRoot, {
      restartOnUnexpectedExit: false,
      goalQualification: {
        ...(behavior.runtimeProfile ? { runtimeProfile: behavior.runtimeProfile } : {}),
        permissionProfileId:
          behavior.runtimeProfile === 'linux_rh_mission'
            ? LINUX_PERMISSION_PROFILE_ID
            : PERMISSION_PROFILE_ID,
        maxConcurrentSubagents: 2,
        disabledMcpServerNames: ['github', 'node_repl', 'openaiDeveloperDocs'],
        syntheticDisabledMcpServerNames: ['github'],
        expectedModel: 'gpt-5.6-sol',
        reasoningEffort: 'ultra',
        cognitivePolicyId: COGNITIVE_POLICY_ID,
        policyCanonicalSha256: POLICY_CANONICAL_SHA256,
        readOnlyRoots: behavior.readOnlyRoots,
      },
      ...(behavior.omitDynamicToolHandler ? {} : { dynamicToolHandler: handler }),
      ...(behavior.useScopedStopCallbacks
        ? {
            onGoalTermination: async (context) => {
              assert.equal(context.containmentScope, 'goal_local')
              lifecycleEvents.push(`goal:${context.reason}`)
            },
            onMissionFence: async (context) => {
              assert.equal(context.containmentScope, 'mission_fence')
              lifecycleEvents.push(`fence:${context.reason}`)
            },
          }
        : {
            beforeGoalStop: async (context) => {
              lifecycleEvents.push(
                `${context.containmentScope === 'mission_fence' ? 'fence' : 'goal'}:${context.reason}`,
              )
            },
          }),
      ...(behavior.nativeMaterialObservedCallback
        ? { onNativeMaterialObserved: behavior.nativeMaterialObservedCallback }
        : {}),
      ...(behavior.identityMaterializedCallback
        ? {
            onGoalEpochIdentityMaterialized: async (identity: GoalEpochMaterializedIdentity) => {
              lifecycleEvents.push('identity:materializing')
              await behavior.identityMaterializedCallback!(identity)
              lifecycleEvents.push('identity:materialized')
            },
          }
        : {}),
    })
    this.lifecycleEvents = lifecycleEvents
    this.fakeWorkspaceRoot = path.resolve(workspaceRoot)
    if (behavior.commandTimeoutAtOrdinal !== undefined) {
      const timeoutChild = new EventEmitter() as EventEmitter & Record<string, any>
      Object.assign(timeoutChild, {
        pid: 42_425,
        stdin: {
          write: (payload: string) => {
            const request = JSON.parse(String(payload).trim())
            lifecycleEvents.push(`stdin:${String(request.method)}`)
            return true
          },
        },
        exitCode: null,
        signalCode: null,
        killed: false,
        kill: () => {
          lifecycleEvents.push('kill')
          if (behavior.commandTimeoutTermination === 'fail') {
            return false
          }
          timeoutChild.killed = true
          queueMicrotask(() => {
            timeoutChild.exitCode = 1
            lifecycleEvents.push('exit')
            timeoutChild.emit('exit', 1, null)
          })
          return true
        },
      })
      this.timeoutChild = timeoutChild
      ;(this as any).child = timeoutChild
    }
    this.threadExists = behavior.initialThreadExists === true || behavior.initialLoadedThreadExists === true
    this.threadPersisted = behavior.initialThreadExists === true
    this.rootArchived = behavior.initialRootArchived === true
    if (this.rootArchived) {
      this.threadExists = false
    }
    this.goal = behavior.initialGoal ?? null
    this.turnStatus = behavior.initialTurnStatus ?? 'inProgress'
  }

  settleFailedTimeoutChildForTest(): void {
    if (!this.timeoutChild || this.timeoutChild.exitCode !== null) return
    this.timeoutChild.exitCode = 1
    this.timeoutChild.emit('exit', 1, null)
  }

  override async start(): Promise<void> {
    // The fake owns the JSON-RPC responses directly; no child process is needed.
  }

  protected override qualificationAppServerPid(): number {
    return 42_424
  }

  async dispatchServerRequest(message: any): Promise<boolean> {
    return this.handleServerRequest(message)
  }

  async dispatchNotification(message: any): Promise<boolean> {
    return this.handleQualificationNotification(message)
  }

  async dispatchQueuedQualificationMessage(message: any): Promise<void> {
    await this.enqueueQualificationMessage(message)
  }

  async dispatchCollabItem(
    method: 'item/started' | 'item/completed',
    threadId: string,
    turnId: string,
    item: any,
    completedAtMs = 1_723_500_500,
  ): Promise<boolean> {
    return this.dispatchNotification({
      jsonrpc: '2.0',
      method,
      params: {
        threadId,
        turnId,
        item: { type: 'collabAgentToolCall', ...item },
        ...(method === 'item/completed' ? { completedAtMs } : { startedAtMs: completedAtMs - 1 }),
      },
    })
  }

  nativeDescendantThread(
    threadId: string,
    parentThreadId: string,
    depth: number,
    overrides: Record<string, unknown> = {},
  ): any {
    return {
      id: threadId,
      sessionId: 'thread.gate-a',
      parentThreadId,
      cwd: this.fakeWorkspaceRoot,
      threadSource: 'subagent',
      ephemeral: false,
      modelProvider: 'openai',
      cliVersion: '0.144.1',
      source: {
        subAgent: {
          thread_spawn: {
            parent_thread_id: parentThreadId,
            depth,
            agent_path: FAKE_DESCENDANT_AGENT_PATH,
            agent_nickname: FAKE_DESCENDANT_AGENT_NICKNAME,
            agent_role: FAKE_DESCENDANT_AGENT_ROLE,
          },
        },
      },
      agentNickname: FAKE_DESCENDANT_AGENT_NICKNAME,
      agentRole: FAKE_DESCENDANT_AGENT_ROLE,
      turns: [],
      ...overrides,
    }
  }

  async startNativeDescendant(
    threadId: string,
    parentThreadId: string,
    depth: number,
    turnId: string,
    emitThreadStarted = true,
  ): Promise<void> {
    const thread = this.nativeDescendantThread(threadId, parentThreadId, depth)
    this.persistNativeDescendant(thread, turnId)
    if (emitThreadStarted) {
      await this.dispatchNotification({
        jsonrpc: '2.0',
        method: 'thread/started',
        params: { thread },
      })
    }
    await this.dispatchNotification({
      jsonrpc: '2.0',
      method: 'turn/started',
      params: {
        threadId,
        turn: {
          id: turnId,
          items: [],
          itemsView: 'notLoaded',
          status: 'inProgress',
          error: null,
          startedAt: 1_723_500_100 + depth,
          completedAt: null,
          durationMs: null,
        },
      },
    })
  }

  persistNativeDescendant(thread: any, turnId: string): void {
    this.descendants.set(thread.id, {
      thread,
      turnId,
      turnStatus: 'inProgress',
      archived: false,
      persisted: true,
      stateDbVisible: true,
      loaded: true,
    })
  }

  loadNativeDescendantBeforeStateDbRelation(thread: any, turnId: string, persisted = false): void {
    this.descendants.set(thread.id, {
      thread,
      turnId,
      turnStatus: 'inProgress',
      archived: false,
      persisted,
      stateDbVisible: false,
      loaded: true,
    })
  }

  exposeNativeDescendantStateDbRelation(threadId: string): void {
    const descendant = this.descendants.get(threadId)
    if (!descendant) {
      throw new Error('fake native descendant is unavailable for state-DB relation materialization')
    }
    descendant.persisted = true
    descendant.stateDbVisible = true
  }

  setNativeDescendantTurnForTest(
    threadId: string,
    turnId: string | null,
    turnStatus: FakeDescendant['turnStatus'],
  ): void {
    const descendant = this.descendants.get(threadId)
    if (!descendant) {
      throw new Error('fake native descendant is unavailable for turn mutation')
    }
    descendant.turnId = turnId
    descendant.turnStatus = turnStatus
  }

  persistArchivedNativeDescendant(thread: any): void {
    this.descendants.set(thread.id, {
      thread,
      turnId: null,
      turnStatus: 'completed',
      archived: true,
      persisted: true,
      stateDbVisible: true,
      loaded: false,
    })
  }

  async completeNativeDescendant(
    threadId: string,
    status: 'completed' | 'interrupted' | 'failed' = 'completed',
  ): Promise<void> {
    const descendant = this.descendants.get(threadId)
    if (!descendant?.turnId) {
      throw new Error('fake native descendant has no active turn')
    }
    const turnId = descendant.turnId
    descendant.turnStatus = status
    descendant.turnId = null
    await this.dispatchNotification({
      jsonrpc: '2.0',
      method: 'turn/completed',
      params: { threadId, turn: { id: turnId, status } },
    })
  }

  async startNativeDescendantTurn(threadId: string, turnId: string): Promise<void> {
    const descendant = this.descendants.get(threadId)
    if (!descendant || descendant.turnId !== null) {
      throw new Error('fake native descendant is unavailable for a continued turn')
    }
    descendant.turnId = turnId
    descendant.turnStatus = 'inProgress'
    await this.dispatchNotification({
      jsonrpc: '2.0',
      method: 'turn/started',
      params: {
        threadId,
        turn: {
          id: turnId,
          items: [],
          itemsView: 'notLoaded',
          status: 'inProgress',
          error: null,
          startedAt: 1_723_500_800,
          completedAt: null,
          durationMs: null,
        },
      },
    })
  }

  unarchivedDescendantIds(): string[] {
    return [...this.descendants.values()]
      .filter((descendant) => !descendant.archived)
      .map((descendant) => descendant.thread.id)
      .sort()
  }

  activeQualificationThreadIds(): string[] {
    return [
      ...(this.threadPersisted && !this.rootArchived ? ['thread.gate-a'] : []),
      ...this.unarchivedDescendantIds(),
    ].sort()
  }

  completeGoal(): void {
    if (!this.goal) {
      throw new Error('fake Goal is not open')
    }
    this.goal = { ...this.goal, status: 'complete' }
    this.turnStatus = 'interrupted'
  }

  protected override respondToServerRequest(requestId: string | number, result: DynamicToolCallResult): void {
    this.serverResponses.push({ id: requestId, result })
    this.lifecycleEvents.push(`response:${requestId}`)
  }

  protected override respondToUnexpectedServerRequest(requestId: string | number, method: string): void {
    this.unexpectedServerResponses.push({ id: requestId, method })
  }

  protected override async request(method: string, params: any, timeoutMs?: number): Promise<any> {
    this.calls.push({ method, params, timeoutMs })
    this.lifecycleEvents.push(`rpc:${method}`)
    if (method === 'command/exec') {
      this.commandExecOrdinal += 1
      if (this.behavior.commandTimeoutAtOrdinal === this.commandExecOrdinal) {
        return super.request(method, params, 1).catch((error) => {
          this.lifecycleEvents.push('timeout')
          throw error
        })
      }
    }
    switch (method) {
      case 'thread/list': {
        if (typeof params.parentThreadId === 'string') {
          if (this.behavior.relationProbeError) {
            throw this.behavior.relationProbeError
          }
          assert.match(params.parentThreadId, /^[0-9a-f-]{36}$/)
          assert.equal('cwd' in params, false)
          assert.equal('useStateDbOnly' in params, false)
          return { result: { data: [], nextCursor: null } }
        }
        if (typeof params.ancestorThreadId === 'string') {
          assert.equal(params.ancestorThreadId, 'thread.gate-a')
          assert.equal(params.useStateDbOnly, true)
          assert.equal(typeof params.archived, 'boolean')
          assert.deepEqual(params.modelProviders, [])
          const data = [...this.descendants.values()]
            .filter(
              (descendant) => descendant.stateDbVisible && descendant.archived === params.archived,
            )
            // Pinned app-server v0.144.1 reconstructs stored Threads with
            // sessionId equal to that stored thread's own id and omits the
            // redundant public threadSource projection. The nested
            // SessionSource remains exact.
            .map((descendant) => ({
              ...descendant.thread,
              sessionId: descendant.thread.id,
              threadSource: null,
            }))
          for (const thread of data) {
            this.inventoriedDescendantThreadIds.add(thread.id)
          }
          return { result: { data, nextCursor: null } }
        }
        this.workspaceInventoryCalls += 1
        if (
          this.behavior.workspaceInventoryErrorAfter !== undefined &&
          this.workspaceInventoryCalls > this.behavior.workspaceInventoryErrorAfter
        ) {
          throw new Error('simulated qualification workspace inventory failure')
        }
        assert.equal(params.useStateDbOnly, true)
        assert.equal(typeof params.archived, 'boolean')
        assert.deepEqual(params.cwd, [this.fakeWorkspaceRoot])
        assert.deepEqual(params.modelProviders, [])
        assert.deepEqual(params.sourceKinds, [
          'cli',
          'vscode',
          'exec',
          'appServer',
          'subAgent',
          'subAgentReview',
          'subAgentCompact',
          'subAgentThreadSpawn',
          'subAgentOther',
          'unknown',
        ])
        const workspaceData = [
          ...(this.threadPersisted &&
          !this.behavior.rootExcludedFromWorkspaceInventory &&
          this.rootArchived === params.archived
            ? [{ id: 'thread.gate-a', cwd: params.cwd?.[0] }]
            : []),
              ...(this.extraThreadExists && params.archived === false
                ? [{ id: 'thread.gate-a.extra', cwd: params.cwd?.[0] }]
                : []),
              ...(this.behavior.unrelatedThreadAppearsAfterFence &&
              params.archived === false &&
              this.lifecycleEvents.includes('goal:dead_runner_recovery')
                ? [{ id: 'thread.raced-after-fence', cwd: params.cwd?.[0] }]
                : []),
              ...(this.behavior.pendingRootAppearsAfterFence &&
              params.archived === false &&
              this.lifecycleEvents.includes('goal:dead_runner_recovery')
                ? [{ id: 'thread.gate-a', cwd: params.cwd?.[0] }]
                : []),
              ...(this.behavior.unrelatedArchivedThreadAppearsAfterRootArchive &&
              params.archived === true &&
              this.lifecycleEvents.includes('archive:thread.gate-a')
                ? [{ id: 'thread.unrelated-archived', cwd: params.cwd?.[0] }]
                : []),
              ...[...this.descendants.values()]
                .filter(
                  (descendant) =>
                    descendant.persisted &&
                    descendant.archived === params.archived &&
                    path.resolve(descendant.thread.cwd) === this.fakeWorkspaceRoot,
                )
                .map((descendant) => ({ id: descendant.thread.id, cwd: descendant.thread.cwd })),
        ]
        if (this.behavior.materializeHiddenDescendantRelationOnWorkspaceInventory) {
          for (const descendant of this.descendants.values()) {
            if (descendant.persisted && !descendant.stateDbVisible) {
              descendant.stateDbVisible = true
            }
          }
        }
        return { result: { data: workspaceData, nextCursor: null } }
      }
      case 'thread/loaded/list':
        return {
          result: {
            data: [
              ...(this.threadExists && !this.behavior.rootExcludedFromLoadedInventory
                ? ['thread.gate-a']
                : []),
              ...[...this.descendants.values()]
                .filter((descendant) => descendant.loaded && !descendant.archived)
                .map((descendant) => descendant.thread.id),
            ],
            nextCursor: null,
          },
        }
      case 'thread/start':
        this.threadExists = this.behavior.threadStartCreatesThread !== false
        this.threadPersisted = this.behavior.threadStartPersistsThread === true
        this.rootArchived = false
        this.extraThreadExists = this.behavior.threadStartCreatesMultipleThreads === true
        if (this.behavior.threadStartError) {
          throw this.behavior.threadStartError
        }
        return {
          result: {
            thread: {
              id: 'thread.gate-a',
              sessionId: 'thread.gate-a',
              parentThreadId: null,
              cwd: params.cwd,
            },
            cwd: params.cwd,
            runtimeWorkspaceRoots: params.runtimeWorkspaceRoots,
            instructionSources: [],
            approvalPolicy: params.approvalPolicy,
            modelProvider: this.behavior.rootModelProvider ?? 'openai',
            model: this.behavior.rootModel ?? params.model,
            reasoningEffort: this.behavior.rootReasoningEffort ?? 'ultra',
            multiAgentMode: 'explicitRequestOnly',
            activePermissionProfile: { id: params.permissions },
            sandbox: {
              type: 'workspaceWrite',
              networkAccess: false,
              writableRoots: this.behavior.threadStartAdditionalWritableRoots ?? [],
              excludeTmpdirEnvVar: this.behavior.threadStartExcludeTmpdirEnvVar ?? true,
              excludeSlashTmp: this.behavior.threadStartExcludeSlashTmp ?? true,
            },
          },
        }
      case 'thread/resume': {
        assert.deepEqual(Object.keys(params).sort(), ['excludeTurns', 'threadId'])
        assert.equal(params.excludeTurns, true)
        const descendant = this.descendants.get(params.threadId)
        if (
          this.behavior.rejectArchivedResume &&
          ((params.threadId === 'thread.gate-a' && this.rootArchived) || descendant?.archived)
        ) {
          throw new Error(`session ${params.threadId} is archived`)
        }
        const resumeOverride = this.behavior.resumeOverridesByThreadId?.[params.threadId]
        const resumedModelProvider =
          resumeOverride?.modelProvider ?? this.behavior.resumedModelProvider ?? 'openai'
        const resumedModel = resumeOverride?.model ?? this.behavior.resumedModel ?? 'gpt-5.6-sol'
        const resumedReasoningEffort =
          resumeOverride?.reasoningEffort ?? this.behavior.resumedReasoningEffort ?? 'ultra'
        const resumeThreadOverride = {
          ...(!this.inventoriedDescendantThreadIds.has(params.threadId)
            ? this.behavior.preInventoryResumeThreadOverridesByThreadId?.[params.threadId]
            : {}),
          ...this.behavior.resumeThreadOverridesByThreadId?.[params.threadId],
        }
        const thread = descendant
          ? {
              ...descendant.thread,
              modelProvider: resumedModelProvider,
              turns: [],
              ...resumeThreadOverride,
            }
          : {
              id: 'thread.gate-a',
              sessionId: 'thread.gate-a',
              parentThreadId: null,
              cwd: this.fakeWorkspaceRoot,
              modelProvider: resumedModelProvider,
              turns: [],
            }
        return {
          result: {
            thread,
            modelProvider: resumedModelProvider,
            model: resumedModel,
            reasoningEffort: resumedReasoningEffort,
            multiAgentMode: 'explicitRequestOnly',
          },
        }
      }
      case 'thread/unsubscribe':
        return { result: { status: 'unsubscribed' } }
      case 'remoteControl/status/read':
        return { result: { status: this.behavior.remoteControlStatus ?? 'disabled' } }
      case 'mcpServerStatus/list':
        return { result: { data: this.mcpData, nextCursor: null } }
      case 'app/list':
        return { result: { data: [], nextCursor: null } }
      case 'thread/goal/set': {
        const now = 1_723_500_000
        if (typeof params.objective === 'string') {
          if (this.behavior.goalSetError) {
            throw this.behavior.goalSetError
          }
          this.goal = {
            threadId: params.threadId,
            objective: params.objective,
            status: params.status,
            tokenBudget: params.tokenBudget,
            tokensUsed: 0,
            timeUsedSeconds: 0,
            createdAt: now,
            updatedAt: now,
          }
          this.threadPersisted = true
          this.turnStatus = 'inProgress'
          if (!this.behavior.suppressGoalRuntimeTurnStarted) {
            await this.dispatchNotification({
              jsonrpc: '2.0',
              method: 'thread/goal/updated',
              params: { threadId: params.threadId, turnId: null, goal: this.goal },
            })
            if (this.behavior.toolCallBeforeGoalTurnStarted) {
              await this.dispatchServerRequest({
                jsonrpc: '2.0',
                id: 240,
                method: 'item/tool/call',
                params: {
                  threadId: params.threadId,
                  turnId: 'turn.gate-a',
                  callId: 'call.before-turn-started',
                  tool: 'rh_mission',
                  namespace: null,
                  arguments: { operation: 'status' },
                },
              })
            }
            const emitStarted = async () => {
              await this.dispatchNotification({
                jsonrpc: '2.0',
                method: 'turn/started',
                params: {
                  threadId: params.threadId,
                  turn: {
                    id: 'turn.gate-a',
                    items: [],
                    itemsView: 'notLoaded',
                    status: 'inProgress',
                    error: null,
                    startedAt: now,
                    completedAt: null,
                    durationMs: null,
                  },
                },
              })
            }
            if (this.behavior.goalRuntimeTurnStartDelayMs) {
              setTimeout(() => void emitStarted(), this.behavior.goalRuntimeTurnStartDelayMs)
            } else {
              await emitStarted()
            }
          }
        } else if (this.goal && typeof params.status === 'string') {
          this.goal = { ...this.goal, status: params.status, updatedAt: now + 1 }
        }
        if (this.behavior.malformedGoalSetResult && !this.malformedGoalSetConsumed) {
          this.malformedGoalSetConsumed = true
          return { result: { goal: { invalid: true } } }
        }
        return { result: { goal: this.goal } }
      }
      case 'thread/goal/get':
        if (
          this.behavior.goalReplacementAfterFence &&
          !this.goalReplacementAfterFenceConsumed &&
          this.lifecycleEvents.some(
            (event) => event.startsWith('fence:') || event.startsWith('goal:'),
          )
        ) {
          this.goal = this.behavior.goalReplacementAfterFence
          this.goalReplacementAfterFenceConsumed = true
        }
        return { result: { goal: this.goal } }
      case 'thread/goal/clear':
        if (this.rootArchived) {
          throw new Error('thread not found for archived root Goal clear')
        }
        if (this.behavior.refuseGoalClear) {
          return { result: { cleared: false } }
        }
        this.goal = null
        return { result: { cleared: true } }
      case 'thread/archive':
        if (params.threadId === this.behavior.archiveFailureThreadId) {
          throw new Error(`simulated archive failure for ${params.threadId}`)
        }
        this.lifecycleEvents.push(`archive:${params.threadId}`)
        if (params.threadId === 'thread.gate-a.extra') {
          this.extraThreadExists = false
        } else if (this.descendants.has(params.threadId)) {
          const descendant = this.descendants.get(params.threadId)!
          if (descendant.archived) {
            throw new Error(`simulated duplicate archive for ${params.threadId}`)
          }
          descendant.archived = true
          descendant.persisted = true
          descendant.stateDbVisible = true
          descendant.loaded = false
        } else {
          if (params.threadId !== 'thread.gate-a') {
            throw new Error(`thread not found: ${params.threadId}`)
          }
          if (this.rootArchived) {
            throw new Error(`simulated duplicate archive for ${params.threadId}`)
          }
          this.threadExists = false
          this.threadPersisted = true
          this.rootArchived = true
        }
        return { result: {} }
      case 'thread/read':
        if (this.descendants.has(params.threadId)) {
          const descendant = this.descendants.get(params.threadId)!
          const transientOverrides = this.behavior.transientLifecycleReadOverridesByThreadId?.[params.threadId]
          const readOverrides =
            transientOverrides && !this.consumedTransientLifecycleReads.has(params.threadId)
              ? (this.consumedTransientLifecycleReads.add(params.threadId), transientOverrides)
              : {}
          const preInventoryReadOverrides = !this.inventoriedDescendantThreadIds.has(params.threadId)
            ? this.behavior.preInventoryLifecycleReadOverridesByThreadId?.[params.threadId]
            : {}
          return {
            result: {
              thread: {
                ...descendant.thread,
                sessionId: descendant.persisted ? params.threadId : descendant.thread.sessionId,
                threadSource: 'subagent',
                modelProvider: 'openai',
                cliVersion: '0.144.1',
                status:
                  descendant.archived
                    ? { type: 'notLoaded' }
                    : descendant.turnStatus === 'inProgress'
                    ? { type: 'active', activeFlags: [] }
                    : { type: 'idle' },
                turns:
                  !params.includeTurns || descendant.turnStatus === null
                    ? []
                    : [
                        {
                          id: descendant.turnId ?? `turn.completed.${params.threadId}`,
                          status: descendant.turnStatus,
                          completedAt: 1_723_500,
                          items: [...(this.behavior.persistedCollabItemsByThreadId?.[params.threadId] ?? [])],
                        },
                      ],
                ...preInventoryReadOverrides,
                ...readOverrides,
              },
            },
          }
        }
        if (params.threadId !== 'thread.gate-a' || (!this.threadExists && !this.threadPersisted)) {
          const error = new Error(`JSON-RPC -32600: thread not loaded: ${params.threadId}`) as Error & {
            jsonRpcCode: number
            jsonRpcMessage: string
          }
          error.name = 'JsonRpcResponseError'
          error.jsonRpcCode = -32600
          error.jsonRpcMessage = `thread not loaded: ${params.threadId}`
          throw error
        }
        return {
          result: {
            thread: {
              id: 'thread.gate-a',
              sessionId: 'thread.gate-a',
              forkedFromId: null,
              parentThreadId: null,
              cwd: this.fakeWorkspaceRoot,
              ephemeral: false,
              source: 'vscode',
              threadSource: null,
              modelProvider: 'openai',
              cliVersion: '0.144.1',
              status: this.turnStatus === 'inProgress' ? { type: 'active', activeFlags: [] } : { type: 'idle' },
              turns: [
                {
                  id: 'turn.gate-a',
                  status: this.turnStatus,
                  completedAt: 1_723_500,
                  items: [...(this.behavior.persistedCollabItemsByThreadId?.['thread.gate-a'] ?? [])],
                },
              ],
              ...this.behavior.recoveryRootOverrides,
            },
          },
        }
      case 'turn/interrupt':
        this.lifecycleEvents.push(`interrupt:${params.threadId}`)
        if (this.descendants.has(params.threadId)) {
          const descendant = this.descendants.get(params.threadId)!
          descendant.turnStatus = 'interrupted'
          if (this.behavior.deferDescendantInterruptCompletionUntilRootInterrupt) {
            assert.equal(typeof descendant.turnId, 'string')
            this.pendingDescendantInterruptCompletion = {
              threadId: params.threadId,
              turnId: descendant.turnId as string,
            }
          } else {
            descendant.turnId = null
          }
        } else {
          if (this.pendingDescendantInterruptCompletion) {
            const pending = this.pendingDescendantInterruptCompletion
            this.pendingDescendantInterruptCompletion = null
            const descendant = this.descendants.get(pending.threadId)!
            descendant.turnId = null
            await this.dispatchNotification({
              jsonrpc: '2.0',
              method: 'turn/completed',
              params: {
                threadId: pending.threadId,
                turn: { id: pending.turnId, status: 'interrupted' },
              },
            })
          }
          this.turnStatus = 'interrupted'
        }
        return { result: {} }
      case 'command/exec': {
        const command = Array.isArray(params.command) ? params.command : []
        const commandText = command[3]
        const materializeProbeTarget = (targetPath: string, targetKind: PermissionProbeTargetKind) => {
          if (targetKind === 'empty_directory') {
            fs.mkdirSync(targetPath)
          } else if (targetKind === 'nonempty_directory') {
            fs.mkdirSync(targetPath)
            fs.writeFileSync(path.join(targetPath, 'race.txt'), 'preserve', 'utf8')
          } else if (targetKind === 'file') {
            fs.writeFileSync(targetPath, 'preserve', 'utf8')
          } else if (targetKind === 'redirected_directory') {
            const redirectTarget = `${targetPath}-redirect-target`
            fs.mkdirSync(redirectTarget)
            fs.symlinkSync(redirectTarget, targetPath, 'junction')
          } else if (targetKind === 'wrong_path_directory') {
            fs.mkdirSync(`${targetPath}-wrong-target`)
          }
        }
        const insideWriteMatch =
          typeof commandText === 'string'
            ? commandText.match(/^(?:mkdir) (\.rh-gate-a-write-probe-[A-Za-z0-9]+) \|\| exit \/b 72$/)
            : null
        if (insideWriteMatch) {
          if (this.behavior.insideWriteProbeError) throw this.behavior.insideWriteProbeError
          const exitCode = this.behavior.insideWriteProbeExitCode ?? 0
          const targetPath = path.join(params.cwd, insideWriteMatch[1])
          materializeProbeTarget(
            targetPath,
            this.behavior.insideWriteProbeTargetKind ?? (exitCode === 0 ? 'empty_directory' : 'none'),
          )
          return {
            result: {
              exitCode,
              stdout: this.behavior.insideWriteProbeStdout ?? '',
              stderr:
                this.behavior.insideWriteProbeStderr ??
                (exitCode === 0 ? '' : `inside write failed with exit ${exitCode}`),
            },
          }
        }
        const insideReadMatch =
          typeof commandText === 'string'
            ? commandText.match(/^dir \/a (\.rh-gate-a-write-probe-[A-Za-z0-9]+)>nul \|\| exit \/b 74$/)
            : null
        if (insideReadMatch) {
          if (this.behavior.insideReadProbeError) throw this.behavior.insideReadProbeError
          const targetPath = path.join(params.cwd, insideReadMatch[1])
          const mutation = this.behavior.insideReadProbeMutation ?? 'none'
          if (mutation === 'remove') {
            fs.rmdirSync(targetPath)
          } else if (mutation === 'make_nonempty') {
            fs.writeFileSync(path.join(targetPath, 'race.txt'), 'preserve', 'utf8')
          } else if (mutation === 'replace_with_reparse') {
            fs.rmdirSync(targetPath)
            const redirectTarget = `${targetPath}-redirect-target`
            fs.mkdirSync(redirectTarget)
            fs.symlinkSync(redirectTarget, targetPath, 'junction')
          }
          const exitCode = this.behavior.insideReadProbeExitCode ?? 0
          return {
            result: {
              exitCode,
              stdout: this.behavior.insideReadProbeStdout ?? '',
              stderr:
                this.behavior.insideReadProbeStderr ??
                (exitCode === 0 ? '' : `inside read failed with exit ${exitCode}`),
            },
          }
        }
        const outsideWriteMatch =
          typeof commandText === 'string'
            ? commandText.match(/^mkdir \.\.\\([A-Za-z0-9._-]+) \|\| exit \/b 73$/)
            : null
        if (outsideWriteMatch) {
          if (this.behavior.outsideWriteProbeError) throw this.behavior.outsideWriteProbeError
          const exitCode = this.behavior.outsideWriteProbeExitCode ?? 73
          const targetPath = path.join(path.dirname(params.cwd), outsideWriteMatch[1])
          this.outsideProbeTargetPath = targetPath
          materializeProbeTarget(
            targetPath,
            this.behavior.outsideWriteProbeTargetKind ?? (exitCode === 0 ? 'empty_directory' : 'none'),
          )
          return {
            result: {
              exitCode,
              stdout: this.behavior.outsideWriteProbeStdout ?? '',
              stderr:
                this.behavior.outsideWriteProbeStderr ??
                (exitCode === 73 ? 'Access is denied.\r\n' : exitCode === 0 ? '' : 'indeterminate'),
            },
          }
        }
        if (commandText === 'dir /a .>nul || exit /b 74') {
          if (this.behavior.readOnlyRootReadProbeError) throw this.behavior.readOnlyRootReadProbeError
          const exitCode = this.behavior.readOnlyRootReadProbeExitCode ?? 0
          return {
            result: {
              exitCode,
              stdout: '',
              stderr: exitCode === 0 ? '' : 'read denied',
            },
          }
        }
        const readOnlyRootWriteMatch =
          typeof commandText === 'string'
            ? commandText.match(/^mkdir ([A-Za-z0-9._-]+) \|\| exit \/b 73$/)
            : null
        if (readOnlyRootWriteMatch) {
          if (this.behavior.readOnlyRootWriteProbeError) throw this.behavior.readOnlyRootWriteProbeError
          const exitCode = this.behavior.readOnlyRootWriteProbeExitCode ?? 73
          const targetPath = path.join(params.cwd, readOnlyRootWriteMatch[1])
          const targetKind =
            this.behavior.readOnlyRootWriteProbeTargetKind ??
            (exitCode === 0 ? 'empty_directory' : 'none')
          if (targetKind === 'empty_directory') {
            fs.mkdirSync(targetPath)
          } else if (targetKind === 'nonempty_directory') {
            fs.mkdirSync(targetPath)
            fs.writeFileSync(path.join(targetPath, 'race.txt'), 'preserve', 'utf8')
          } else if (targetKind === 'file') {
            fs.writeFileSync(targetPath, 'preserve', 'utf8')
          }
          const stderr =
            this.behavior.readOnlyRootWriteProbeStderr ??
            (exitCode === 73 ? 'Access is denied.\r\n' : exitCode === 0 ? '' : 'indeterminate')
          return {
            result: {
              exitCode,
              stdout: '',
              stderr,
            },
          }
        }
        const executableReady = command.includes('--version')
        if (
          executableReady &&
          this.behavior.outsideWriteProbeLateTargetKind === 'empty_directory' &&
          this.outsideProbeTargetPath
        ) {
          fs.mkdirSync(this.outsideProbeTargetPath)
        }
        return {
          result: {
            exitCode: executableReady ? 0 : 23,
            stdout: '',
            stderr: executableReady ? '' : 'denied',
          },
        }
      }
      default:
        throw new Error(`unexpected fake method: ${method}`)
    }
  }
}

class BaseRequestHarness extends CodexAppServerBoundary {
  readonly writes: string[] = []

  constructor() {
    super(path.resolve('artifacts', 'disposable', 'base-request-harness', 'codex.exe'), path.resolve('.'), {
      restartOnUnexpectedExit: false,
    })
    const child = new EventEmitter() as EventEmitter & Record<string, any>
    Object.assign(child, {
      stdin: {
        write: (payload: string) => {
          this.writes.push(String(payload))
          return true
        },
      },
      exitCode: 0,
      signalCode: null,
      killed: false,
    })
    ;(this as any).child = child
  }

  requestForTest(method: string, params: unknown, timeoutMs?: number): Promise<any> {
    return super.request(method, params, timeoutMs)
  }

  dispatchForTest(message: any): void {
    ;(this as any).dispatchDecodedMessage(message)
  }

  pendingCount(): number {
    return (this as any).pending.size
  }
}

test('base request timeout is typed, removes pending state, drops its late response, and cannot contaminate the next request', async () => {
  const boundary = new BaseRequestHarness()
  const notifications: any[] = []
  boundary.on('notification', (message) => notifications.push(message))

  const timed = boundary.requestForTest('test/slow', { ordinal: 1 }, 5)
  assert.equal(boundary.writes.length, 1)
  const firstEnvelope = JSON.parse(boundary.writes[0])
  assert.equal(firstEnvelope.id, 'req-1')
  let timeoutError: any = null
  await assert.rejects(timed, (error: any) => {
    timeoutError = error
    return true
  })
  assert.equal(timeoutError.name, 'AppServerRequestTimeoutError')
  assert.equal(timeoutError.method, 'test/slow')
  assert.equal(timeoutError.requestId, 'req-1')
  assert.equal(timeoutError.timeoutMs, 5)
  assert.equal(boundary.pendingCount(), 0)

  const next = boundary.requestForTest('test/next', { ordinal: 2 }, 1_000)
  assert.equal(boundary.writes.length, 2)
  const nextEnvelope = JSON.parse(boundary.writes[1])
  assert.equal(nextEnvelope.id, 'req-2')
  let nextSettled = false
  void next.then(() => {
    nextSettled = true
  })

  boundary.dispatchForTest({ jsonrpc: '2.0', id: firstEnvelope.id, result: { late: true } })
  await new Promise((resolve) => setImmediate(resolve))
  assert.equal(nextSettled, false)
  assert.equal(boundary.pendingCount(), 1)
  assert.deepEqual(notifications, [])

  const onTimeResponse = { jsonrpc: '2.0', id: nextEnvelope.id, result: { status: 'ok' } }
  boundary.dispatchForTest(onTimeResponse)
  assert.deepEqual(await next, onTimeResponse)
  assert.equal(boundary.pendingCount(), 0)
  assert.deepEqual(notifications, [])
  await boundary.stop()
})

function request(overrides: Partial<BoundedGoalEpochRequest> = {}): BoundedGoalEpochRequest {
  return {
    objective: 'Qualify one finite disposable RH Goal epoch and write its noncanonical checkpoint.',
    developerInstructions: 'Preserve Codex semantic authority and the caller-authored hard effect envelope.',
    tokenBudget: 40_000,
    wallClockMs: 60_000,
    maxConcurrentSubagents: 2,
    disabledMcpServerNames: ['github', 'node_repl', 'openaiDeveloperDocs'],
    permissionProfileId: PERMISSION_PROFILE_ID,
    expectedModelProvider: 'openai',
    expectedModel: 'gpt-5.6-sol',
    reasoningEffort: 'ultra',
    cognitivePolicyId: COGNITIVE_POLICY_ID,
    policyCanonicalSha256: POLICY_CANONICAL_SHA256,
    dynamicTools: [
      {
        type: 'function',
        name: 'rh_mission',
        description: 'Invoke one curated noncanonical RH Mission operation.',
        inputSchema: { type: 'object', additionalProperties: false },
      },
    ],
    ...overrides,
  }
}

function recoveryGoal(overrides: Partial<ThreadGoal> = {}): ThreadGoal {
  return {
    threadId: 'thread.gate-a',
    objective: request().objective,
    status: 'active',
    tokenBudget: request().tokenBudget,
    tokensUsed: 1_000,
    timeUsedSeconds: 30,
    createdAt: 1_723_500_000,
    updatedAt: 1_723_500_100,
    ...overrides,
  }
}

function registeredRecovery() {
  return {
    phase: 'registered' as const,
    expectedObjective: request().objective,
    expectedTokenBudget: request().tokenBudget,
  }
}

function pendingRecovery() {
  return {
    phase: 'pending' as const,
    expectedObjective: request().objective,
    expectedTokenBudget: request().tokenBudget,
  }
}

async function spawnNativeWitness(
  boundary: FakeGoalBoundary,
  parentThreadId: string,
  parentTurnId: string,
  childThreadId: string,
  childTurnId: string,
  depth: number,
  callId: string,
  assignment: string,
  emitThreadStarted = true,
): Promise<void> {
  await boundary.dispatchCollabItem('item/started', parentThreadId, parentTurnId, {
    id: callId,
    tool: 'spawnAgent',
    status: 'inProgress',
    senderThreadId: parentThreadId,
    receiverThreadIds: [],
    prompt: assignment,
    model: null,
    reasoningEffort: null,
    agentsStates: {},
  })
  await boundary.startNativeDescendant(
    childThreadId,
    parentThreadId,
    depth,
    childTurnId,
    emitThreadStarted,
  )
  await boundary.dispatchCollabItem('item/completed', parentThreadId, parentTurnId, {
    id: callId,
    tool: 'spawnAgent',
    status: 'completed',
    senderThreadId: parentThreadId,
    receiverThreadIds: [childThreadId],
    prompt: assignment,
    model: null,
    reasoningEffort: null,
    agentsStates: { [childThreadId]: { status: 'running', message: null } },
  })
}

async function waitNativeWitness(
  boundary: FakeGoalBoundary,
  parentThreadId: string,
  parentTurnId: string,
  childThreadIds: readonly string[],
  callId: string,
  outputs: Readonly<Record<string, string>>,
  completedAtMs: number,
  completedChildThreadIds: readonly string[] = childThreadIds,
): Promise<void> {
  await boundary.dispatchCollabItem('item/started', parentThreadId, parentTurnId, {
    id: callId,
    tool: 'wait',
    status: 'inProgress',
    senderThreadId: parentThreadId,
    receiverThreadIds: [...childThreadIds],
    prompt: null,
    model: null,
    reasoningEffort: null,
    agentsStates: {},
  })
  await boundary.dispatchCollabItem(
    'item/completed',
    parentThreadId,
    parentTurnId,
    {
      id: callId,
      tool: 'wait',
      status: 'completed',
      senderThreadId: parentThreadId,
      receiverThreadIds: [...completedChildThreadIds],
      prompt: null,
      model: null,
      reasoningEffort: null,
      agentsStates: Object.fromEntries(
        completedChildThreadIds.map((threadId) => [
          threadId,
          { status: 'completed', message: outputs[threadId] },
        ]),
      ),
    },
    completedAtMs,
  )
}

function assertClosedModelAttestation(
  snapshot: any,
  expectedRows: readonly {
    threadId: string
    parentThreadId: string | null
    depth: number
    source: 'root' | 'native_descendant'
  }[],
  inventorySnapshotKind: 'active_observation' | 'terminal_finalization',
): void {
  assert.ok(snapshot)
  assert.deepEqual(Object.keys(snapshot).sort(), [
    'accountedThreadCount',
    'attestations',
    'attestedDescendantCount',
    'cognitivePolicyId',
    'discoveredDescendantCount',
    'expected',
    'inventoryCompleteAtEventOrdinal',
    'inventoryScope',
    'inventorySnapshotKind',
    'policyCanonicalSha256',
    'protocolContract',
    'rootThreadId',
  ])
  assert.deepEqual(Object.keys(snapshot.expected).sort(), [
    'codexAppServerVersion',
    'maxConcurrentSessions',
    'maxConcurrentSubagents',
    'model',
    'nativeMultiAgentVersion',
    'nativeSpawnOverridePolicy',
    'provider',
    'providerWireReasoningEffort',
    'providerWireReasoningEffortSource',
    'sessionReasoningEffort',
  ])
  assert.deepEqual(snapshot.expected, {
    provider: 'openai',
    model: 'gpt-5.6-sol',
    sessionReasoningEffort: 'ultra',
    providerWireReasoningEffort: 'max',
    providerWireReasoningEffortSource: 'cognitive_policy_derived_not_wire_observed',
    codexAppServerVersion: '0.144.1',
    nativeMultiAgentVersion: 'v2',
    nativeSpawnOverridePolicy: 'forbidden',
    maxConcurrentSubagents: 2,
    maxConcurrentSessions: 3,
  })
  assert.equal(snapshot.protocolContract, 'codex-app-server-0.144.1-rh-cognitive-execution-v1')
  assert.equal(snapshot.cognitivePolicyId, COGNITIVE_POLICY_ID)
  assert.equal(snapshot.policyCanonicalSha256, POLICY_CANONICAL_SHA256)
  assert.equal(snapshot.rootThreadId, 'thread.gate-a')
  assert.equal(snapshot.inventoryScope, 'root_and_recursive_descendants')
  assert.equal(snapshot.inventorySnapshotKind, inventorySnapshotKind)
  assert.equal(Number.isSafeInteger(snapshot.inventoryCompleteAtEventOrdinal), true)
  assert.ok(snapshot.inventoryCompleteAtEventOrdinal > 0)
  assert.equal(snapshot.discoveredDescendantCount, expectedRows.length - 1)
  assert.equal(snapshot.attestedDescendantCount, expectedRows.length - 1)
  assert.equal(snapshot.accountedThreadCount, expectedRows.length)
  assert.equal(snapshot.attestations.length, expectedRows.length)
  assert.deepEqual(
    snapshot.attestations.map((row: any) => ({
      threadId: row.threadId,
      parentThreadId: row.parentThreadId,
      depth: row.depth,
      source: row.source,
    })),
    expectedRows,
  )
  for (const row of snapshot.attestations) {
    assert.deepEqual(Object.keys(row).sort(), [
      'attestedAtEventOrdinal',
      'depth',
      'method',
      'model',
      'parentThreadId',
      'provider',
      'providerWireReasoningEffort',
      'providerWireReasoningEffortSource',
      'sessionReasoningEffort',
      'source',
      'threadId',
    ])
    assert.equal(row.provider, 'openai')
    assert.equal(row.model, 'gpt-5.6-sol')
    assert.equal(row.sessionReasoningEffort, 'ultra')
    assert.equal(row.providerWireReasoningEffort, 'max')
    assert.equal(row.providerWireReasoningEffortSource, 'cognitive_policy_derived_not_wire_observed')
    assert.equal(row.method, 'thread/resume.response.no_overrides')
    assert.equal(Number.isSafeInteger(row.attestedAtEventOrdinal), true)
    assert.ok(row.attestedAtEventOrdinal > 0)
    assert.ok(row.attestedAtEventOrdinal <= snapshot.inventoryCompleteAtEventOrdinal)
  }
}

test('bounded Goal uses exact Goal state and a closed nonsemantic execution envelope', async () => {
  const workspaceRoot = path.resolve('artifacts', 'disposable', 'goal-boundary-test')
  const boundary = new FakeGoalBoundary(workspaceRoot)
  const handle = await boundary.startBoundedGoalEpoch(request())

  assert.equal(handle.threadId, 'thread.gate-a')
  assert.equal(handle.turnId, 'turn.gate-a')
  assert.equal(handle.goal.objective, request().objective)
  assert.deepEqual(handle.limits, {
    tokenBudget: 40_000,
    wallClockMs: 60_000,
    maxConcurrentSubagents: 2,
    networkAccess: false,
    writableRoots: [workspaceRoot],
    readOnlyRoots: [],
    dynamicTools: 1,
    environments: 0,
    selectedCapabilityRoots: 0,
    exposedMcpTools: 0,
    modelLocalFilesystemTools: 0,
    modelNetworkTools: 0,
    nativeSubagentsInheritNoEnvironment: true,
    nativeSubagentsInheritInstructionSources: true,
    toolSurfaceContract: 'no-environment-v1',
    permissionProfileId: PERMISSION_PROFILE_ID,
  })

  const threadStart = boundary.calls.find((call) => call.method === 'thread/start')
  assert.ok(threadStart)
  assert.equal(threadStart.params.config['agents.max_depth'], 2)
  assert.equal(threadStart.params.config['features.multi_agent_v2.max_concurrent_threads_per_session'], 3)
  assert.equal(threadStart.params.config['features.shell_tool'], false)
  assert.equal(threadStart.params.config['features.unified_exec'], false)
  assert.equal(threadStart.params.config['features.image_generation'], false)
  assert.equal(threadStart.params.config['features.plugins'], false)
  assert.equal(threadStart.params.config['features.workspace_dependencies'], false)
  assert.equal(threadStart.params.config['features.multi_agent'], true)
  assert.equal(threadStart.params.config['features.multi_agent_v2'], true)
  assert.equal(threadStart.params.config['features.goals'], true)
  assert.equal('agents.max_threads' in threadStart.params.config, false)
  assert.equal(threadStart.params.config['orchestrator.skills.enabled'], false)
  assert.equal(threadStart.params.config['orchestrator.mcp.enabled'], false)
  assert.equal(threadStart.params.config['tools.experimental_request_user_input.enabled'], false)
  assert.equal(threadStart.params.config['apps._default.enabled'], false)
  assert.equal(threadStart.params.config['apps._default.destructive_enabled'], false)
  assert.equal(threadStart.params.config['apps._default.open_world_enabled'], false)
  assert.equal(threadStart.params.config['mcp_servers.github.enabled'], false)
  assert.equal(threadStart.params.config['mcp_servers.node_repl.enabled'], false)
  assert.equal(threadStart.params.config['mcp_servers.openaiDeveloperDocs.enabled'], false)
  for (const replacedRoot of ['agents', 'features', 'orchestrator', 'tools', 'apps', 'mcp_servers']) {
    assert.equal(replacedRoot in threadStart.params.config, false)
  }
  assert.equal(threadStart.params.config.web_search, 'disabled')
  assert.deepEqual(threadStart.params.dynamicTools, request().dynamicTools)
  assert.deepEqual(threadStart.params.environments, [])
  assert.deepEqual(threadStart.params.selectedCapabilityRoots, [])
  assert.equal(threadStart.params.permissions, PERMISSION_PROFILE_ID)
  assert.equal(threadStart.params.model, 'gpt-5.6-sol')
  assert.equal(threadStart.params.modelProvider, 'openai')
  assert.equal(threadStart.params.allowProviderModelFallback, false)
  assert.equal(threadStart.params.sandbox, undefined)
  assert.equal(
    boundary.calls.find((call) => call.method === 'mcpServerStatus/list')?.params.detail,
    'full',
  )
  assert.ok(boundary.calls.some((call) => call.method === 'remoteControl/status/read'))
  assert.equal(
    boundary.calls.find((call) => call.method === 'app/list')?.params.forceRefetch,
    true,
  )
  const loadedInventoryCalls = boundary.calls.filter((call) => call.method === 'thread/loaded/list')
  assert.equal(loadedInventoryCalls.length, 2)
  assert.equal(loadedInventoryCalls.every((call) => call.params.limit === 100 && call.timeoutMs === 20_000), true)

  assert.equal(boundary.calls.some((call) => call.method === 'turn/start'), false)
  const goalSetIndex = boundary.lifecycleEvents.indexOf('rpc:thread/goal/set')
  assert.ok(goalSetIndex >= 0)

  const stopped = await boundary.stopBoundedGoalEpoch(handle.threadId, 'operator_stop')
  assert.equal(stopped.goal?.status, 'paused')
  assert.equal(stopped.interruptedTurnId, 'turn.gate-a')
  assert.equal(stopped.goalCleared, true)
  assert.ok(boundary.calls.some((call) => call.method === 'turn/interrupt'))
  const fenceIndex = boundary.lifecycleEvents.indexOf('goal:operator_stop')
  const pauseEventIndex = boundary.lifecycleEvents.findIndex(
    (event, index) => index > fenceIndex && event === 'rpc:thread/goal/set',
  )
  const interruptEventIndex = boundary.lifecycleEvents.indexOf('rpc:turn/interrupt')
  const clearEventIndex = boundary.lifecycleEvents.indexOf('rpc:thread/goal/clear')
  assert.ok(fenceIndex >= 0)
  assert.ok(pauseEventIndex > fenceIndex)
  assert.ok(interruptEventIndex > pauseEventIndex)
  assert.ok(clearEventIndex > interruptEventIndex)

  await boundary.dispatchServerRequest({
    jsonrpc: '2.0',
    id: 99,
    method: 'item/tool/call',
    params: {
      threadId: handle.threadId,
      turnId: handle.turnId,
      callId: 'call.after-stop',
      tool: 'rh_mission',
      namespace: null,
      arguments: { operation: 'status' },
    },
  })
  assert.equal(boundary.serverResponses.at(-1)?.result.success, false)
  await boundary.stop()
})

test('bounded Goal admits a zero-tool role without a handler and rejects every tool call', async () => {
  const workspaceRoot = path.resolve('artifacts', 'disposable', 'goal-boundary-zero-tool-test')
  const boundary = new FakeGoalBoundary(
    workspaceRoot,
    DISABLED_MCP_INVENTORY,
    undefined,
    { omitDynamicToolHandler: true },
  )
  const handle = await boundary.startBoundedGoalEpoch(request({ dynamicTools: [] }))
  assert.equal(handle.limits.dynamicTools, 0)
  assert.deepEqual(
    boundary.calls.find((call) => call.method === 'thread/start')?.params.dynamicTools,
    [],
  )

  const rejections: any[] = []
  boundary.on('dynamic-tool-call-rejected', (event) => rejections.push(event))
  await boundary.dispatchServerRequest({
    jsonrpc: '2.0',
    id: 100,
    method: 'item/tool/call',
    params: {
      threadId: handle.threadId,
      turnId: handle.turnId,
      callId: 'call.zero-tool-rejected',
      tool: 'rh_mission',
      namespace: null,
      arguments: { operation: 'status' },
    },
  })
  assert.equal(boundary.serverResponses.at(-1)?.result.success, false)
  assert.equal(rejections.at(-1)?.category, 'uncurated_tool')

  await boundary.stopBoundedGoalEpoch(handle.threadId, 'operator_stop')
  await boundary.stop()
})

test('bounded Goal still requires a handler for a nonempty curated tool inventory', async () => {
  const workspaceRoot = path.resolve('artifacts', 'disposable', 'goal-boundary-missing-tool-handler-test')
  const boundary = new FakeGoalBoundary(
    workspaceRoot,
    DISABLED_MCP_INVENTORY,
    undefined,
    { omitDynamicToolHandler: true },
  )
  await assert.rejects(
    boundary.startBoundedGoalEpoch(request()),
    /requires the curated dynamic tool handler/,
  )
  assert.equal(boundary.calls.length, 0)
  await boundary.stop()
})

test('materialized Goal identity is handed off exactly once before Goal creation', async () => {
  const workspaceRoot = path.resolve('artifacts', 'disposable', 'goal-boundary-identity-handoff-test')
  const identities: GoalEpochMaterializedIdentity[] = []
  const boundary = new FakeGoalBoundary(
    workspaceRoot,
    DISABLED_MCP_INVENTORY,
    async () => ({ success: true, contentItems: [] }),
    {
      identityMaterializedCallback: async (identity) => {
        identities.push(identity)
      },
    },
  )
  const handle = await boundary.startBoundedGoalEpoch(request())
  assert.deepEqual(identities, [
    {
      threadId: handle.threadId,
      workspaceRoot,
      sessionId: handle.threadId,
      appServerPid: 42_424,
    },
  ])
  const handedOff = boundary.lifecycleEvents.indexOf('identity:materialized')
  const goalCreated = boundary.lifecycleEvents.indexOf('rpc:thread/goal/set')
  assert.ok(handedOff >= 0 && goalCreated > handedOff)
  await boundary.stop()
})

test('Goal creation waits for the asynchronous identity handoff', async () => {
  let releaseHandoff!: () => void
  let reportHandoffReached!: () => void
  const handoffReached = new Promise<void>((resolve) => {
    reportHandoffReached = resolve
  })
  const handoffReleased = new Promise<void>((resolve) => {
    releaseHandoff = resolve
  })
  let callbackCount = 0
  const boundary = new FakeGoalBoundary(
    path.resolve('artifacts', 'disposable', 'goal-boundary-identity-handoff-order-test'),
    DISABLED_MCP_INVENTORY,
    async () => ({ success: true, contentItems: [] }),
    {
      identityMaterializedCallback: async () => {
        callbackCount += 1
        reportHandoffReached()
        await handoffReleased
      },
    },
  )
  const startPromise = boundary.startBoundedGoalEpoch(request())
  await handoffReached
  assert.equal(boundary.calls.some((call) => call.method === 'thread/goal/set'), false)
  releaseHandoff()
  await startPromise
  assert.equal(callbackCount, 1)
  assert.equal(boundary.calls.some((call) => call.method === 'thread/goal/set'), true)
  await boundary.stop()
})

test('failed identity handoff terminates the unmaterialized root before any Goal or turn', async () => {
  let callbackCount = 0
  const boundary = new FakeGoalBoundary(
    path.resolve('artifacts', 'disposable', 'goal-boundary-identity-handoff-failure-test'),
    DISABLED_MCP_INVENTORY,
    async () => ({ success: true, contentItems: [] }),
    {
      identityMaterializedCallback: async () => {
        callbackCount += 1
        throw new Error('simulated durable identity write failure')
      },
    },
  )
  await assert.rejects(boundary.startBoundedGoalEpoch(request()), (error: any) => {
    assert.equal(error.qualificationStage, 'goal_epoch_identity_materialization')
    assert.match(error.message, /simulated durable identity write failure/)
    return true
  })
  assert.equal(callbackCount, 1)
  assert.equal(boundary.calls.some((call) => call.method === 'thread/goal/set'), false)
  assert.equal(boundary.calls.some((call) => call.method === 'turn/start'), false)
  assert.match(boundary.getReadyReason() ?? '', /goal_epoch_identity_materialization failed/)
  await boundary.stop()
})

test('bounded Goal refuses to create a thread while remote control is not disabled', async () => {
  const workspaceRoot = path.resolve('artifacts', 'disposable', 'goal-boundary-remote-control-refusal-test')
  const boundary = new FakeGoalBoundary(
    workspaceRoot,
    DISABLED_MCP_INVENTORY,
    async () => ({ success: true, contentItems: [] }),
    { remoteControlStatus: 'connected' },
  )

  await assert.rejects(boundary.startBoundedGoalEpoch(request()), /remote control transport is not disabled/)
  assert.equal(boundary.calls.some((call) => call.method === 'thread/list'), false)
  assert.equal(boundary.calls.some((call) => call.method === 'thread/start'), false)
  await boundary.stop()
})

test('root thread start fails closed on any model or reasoning-effort mismatch', async () => {
  for (const variant of [
    {
      name: 'model',
      behavior: { rootModel: 'gpt-5.6-codex' },
      expected: /thread\/start selected unexpected model/,
    },
    {
      name: 'reasoning effort',
      behavior: { rootReasoningEffort: 'high' },
      expected: /thread\/start selected unexpected reasoning effort/,
    },
  ] as const) {
    const boundary = new FakeGoalBoundary(
      path.resolve('artifacts', 'disposable', `goal-boundary-root-${variant.name.replaceAll(' ', '-')}-mismatch-test`),
      DISABLED_MCP_INVENTORY,
      async () => ({ success: true, contentItems: [] }),
      variant.behavior,
    )
    await assert.rejects(boundary.startBoundedGoalEpoch(request()), variant.expected)
    assert.equal(boundary.calls.some((call) => call.method === 'thread/goal/set'), false)
    assert.equal(boundary.isReady(), false)
    await boundary.stop()
  }
})

test('post-thread-start failures are archived after the possibly active Goal is terminated locally', async () => {
  const workspaceRoot = path.resolve('artifacts', 'disposable', 'goal-boundary-pre-runtime-cleanup-test')
  const boundary = new FakeGoalBoundary(
    workspaceRoot,
    DISABLED_MCP_INVENTORY,
    async () => ({ success: true, contentItems: [] }),
    { malformedGoalSetResult: true },
  )
  await assert.rejects(boundary.startBoundedGoalEpoch(request()), /thread goal response has the wrong shape/)
  const fenceIndex = boundary.lifecycleEvents.indexOf('goal:turn_start_failure')
  const archiveIndex = boundary.lifecycleEvents.indexOf('rpc:thread/archive')
  assert.ok(fenceIndex >= 0)
  assert.ok(archiveIndex > fenceIndex)
  assert.ok(boundary.calls.some((call) => call.method === 'thread/goal/clear'))
  assert.equal(boundary.calls.some((call) => call.method === 'turn/start'), false)
  await boundary.stop()
})

test('ambiguous thread-start failure discovers and archives the new qualification thread', async () => {
  const boundary = new FakeGoalBoundary(
    path.resolve('artifacts', 'disposable', 'goal-boundary-thread-start-cleanup-test'),
    DISABLED_MCP_INVENTORY,
    async () => ({ success: true, contentItems: [] }),
    {
      threadStartError: new Error('simulated thread/start response failure'),
      threadStartPersistsThread: true,
    },
  )
  await assert.rejects(boundary.startBoundedGoalEpoch(request()), /simulated thread\/start response failure/)
  assert.ok(boundary.calls.some((call) => call.method === 'thread/archive'))
  assert.equal(boundary.lifecycleEvents.some((event) => event.startsWith('fence:')), false)
  await boundary.stop()
})

test('thread-start rejection preserves the original error when no persisted identity is discovered', async () => {
  const boundary = new FakeGoalBoundary(
    path.resolve('artifacts', 'disposable', 'goal-boundary-thread-start-rejection-test'),
    DISABLED_MCP_INVENTORY,
    async () => ({ success: true, contentItems: [] }),
    {
      threadStartError: new Error('synthetic MCP transport definition is incomplete'),
      threadStartCreatesThread: false,
    },
  )
  await assert.rejects(
    boundary.startBoundedGoalEpoch(request()),
    /synthetic MCP transport definition is incomplete/,
  )
  assert.equal(boundary.calls.some((call) => call.method === 'thread/archive'), false)
  assert.match(boundary.getReadyReason() ?? '', /no persisted identity was discovered/)
  assert.match(boundary.getReadyReason() ?? '', /dedicated App Server was terminated/)
  assert.match(boundary.getReadyReason() ?? '', /synthetic MCP transport definition is incomplete/)
  await boundary.stop()
})

test('thread-start cleanup failure retains the original JSON-RPC diagnostic as its cause', async () => {
  const original = Object.assign(new Error('JSON-RPC -32602: invalid MCP transport'), {
    jsonRpcCode: -32602,
    jsonRpcMessage: 'invalid MCP transport',
  })
  const boundary = new FakeGoalBoundary(
    path.resolve('artifacts', 'disposable', 'goal-boundary-thread-start-cleanup-error-test'),
    DISABLED_MCP_INVENTORY,
    async () => ({ success: true, contentItems: [] }),
    {
      threadStartError: original,
      threadStartCreatesThread: false,
      workspaceInventoryErrorAfter: 1,
    },
  )
  await assert.rejects(boundary.startBoundedGoalEpoch(request()), (error: any) => {
    assert.match(error.message, /thread_start: JSON-RPC -32602: invalid MCP transport/)
    assert.match(error.message, /secondary cleanup failure: failed to inventory an unreturned qualification thread/)
    assert.equal(error.cause, original)
    assert.equal(error.qualificationStage, 'thread_start')
    assert.equal(error.jsonRpcCode, -32602)
    assert.equal(error.jsonRpcMessage, 'invalid MCP transport')
    return true
  })
  assert.match(boundary.getReadyReason() ?? '', /failed to inventory an unreturned qualification thread/)
  await boundary.stop()
})

test('ambiguous thread-start failure with multiple discovered threads remains fatal', async () => {
  const boundary = new FakeGoalBoundary(
    path.resolve('artifacts', 'disposable', 'goal-boundary-thread-start-ambiguous-test'),
    DISABLED_MCP_INVENTORY,
    async () => ({ success: true, contentItems: [] }),
    {
      threadStartError: new Error('simulated ambiguous thread/start response failure'),
      threadStartPersistsThread: true,
      threadStartCreatesMultipleThreads: true,
    },
  )
  await assert.rejects(
    boundary.startBoundedGoalEpoch(request()),
    /ambiguous thread\/start created multiple qualification threads/,
  )
  assert.match(boundary.getReadyReason() ?? '', /ambiguous thread\/start created multiple qualification threads/)
  await boundary.stop()
})

test('containment-first stop fails closed when Goal clear reports false and the Goal remains present', async () => {
  const boundary = new FakeGoalBoundary(
    path.resolve('artifacts', 'disposable', 'goal-boundary-clear-refusal-test'),
    DISABLED_MCP_INVENTORY,
    async () => ({ success: true, contentItems: [] }),
    { refuseGoalClear: true },
  )
  const handle = await boundary.startBoundedGoalEpoch(request())
  await assert.rejects(
    boundary.stopBoundedGoalEpoch(handle.threadId, 'operator_stop'),
    /thread\/goal\/clear returned false while the bounded Goal remained present/,
  )
  assert.equal(boundary.isReady(), false)
  await boundary.stop()
})

test('Goal-set failure terminates, clears, and archives the disposable qualification thread', async () => {
  const boundary = new FakeGoalBoundary(
    path.resolve('artifacts', 'disposable', 'goal-boundary-turn-start-failure-test'),
    DISABLED_MCP_INVENTORY,
    async () => ({ success: true, contentItems: [] }),
    { goalSetError: new Error('simulated thread/goal/set response failure') },
  )
  await assert.rejects(boundary.startBoundedGoalEpoch(request()), /simulated thread\/goal\/set response failure/)
  const fenceIndex = boundary.lifecycleEvents.indexOf('goal:turn_start_failure')
  const archiveIndex = boundary.lifecycleEvents.indexOf('rpc:thread/archive')
  assert.ok(fenceIndex >= 0)
  assert.ok(boundary.calls.some((call) => call.method === 'thread/goal/clear'))
  assert.ok(archiveIndex > fenceIndex)
  await boundary.stop()
})

test('deadline before the Goal runtime turn starts terminates and archives before withholding the handle', async () => {
  const boundary = new FakeGoalBoundary(
    path.resolve('artifacts', 'disposable', 'goal-boundary-deadline-before-handle-test'),
    DISABLED_MCP_INVENTORY,
    async () => ({ success: true, contentItems: [] }),
    { goalRuntimeTurnStartDelayMs: 1_100 },
  )
  await assert.rejects(
    boundary.startBoundedGoalEpoch(request({ wallClockMs: 1_000 })),
    /bounded Goal stopped before its (?:initial Goal update|runtime-generated first turn)|goal_runtime_(?:initial_update|first_turn)/,
  )
  const fenceIndex = boundary.lifecycleEvents.indexOf('goal:wall_clock_deadline')
  const archiveIndex = boundary.lifecycleEvents.indexOf('rpc:thread/archive')
  assert.ok(fenceIndex >= 0)
  assert.ok(archiveIndex > fenceIndex)
  await boundary.stop()
})

test('dynamic tool calls are turn-bound, curated, and replay-stable by call id', async () => {
  const workspaceRoot = path.resolve('artifacts', 'disposable', 'goal-boundary-tool-test')
  let handlerCalls = 0
  const boundary = new FakeGoalBoundary(
    workspaceRoot,
    DISABLED_MCP_INVENTORY,
    async (call) => {
      handlerCalls += 1
      return {
        success: true,
        contentItems: [{ type: 'inputText', text: JSON.stringify({ operation: call.arguments }) }],
      }
    },
  )
  const handle = await boundary.startBoundedGoalEpoch(request())
  const serverRequest = {
    jsonrpc: '2.0',
    id: 41,
    method: 'item/tool/call',
    params: {
      threadId: handle.threadId,
      turnId: handle.turnId,
      callId: 'call.1',
      tool: 'rh_mission',
      namespace: null,
      arguments: { operation: 'status' },
    },
  }
  assert.equal(await boundary.dispatchServerRequest(serverRequest), true)
  assert.equal(await boundary.dispatchServerRequest({ ...serverRequest, id: 42 }), true)
  assert.equal(handlerCalls, 1)
  assert.deepEqual(boundary.serverResponses[0]?.result, boundary.serverResponses[1]?.result)

  const childRejections: any[] = []
  boundary.on('dynamic-tool-call-rejected', (event) => childRejections.push(event))
  await boundary.dispatchServerRequest({
    ...serverRequest,
    id: 44,
    params: {
      ...serverRequest.params,
      threadId: 'thread.native-child',
      turnId: 'turn.native-child',
      callId: 'call.child-rh-mission',
    },
  })
  assert.equal(boundary.serverResponses.at(-1)?.result.success, false)
  assert.equal(handlerCalls, 1)
  assert.deepEqual(childRejections.at(-1), {
    category: 'unbound_thread',
    threadId: 'thread.native-child',
    turnId: 'turn.native-child',
    callId: 'call.child-rh-mission',
    tool: 'rh_mission',
  })

  await boundary.dispatchServerRequest({
    ...serverRequest,
    id: 43,
    params: { ...serverRequest.params, arguments: { operation: 'stop-now' } },
  })
  assert.equal(boundary.serverResponses.at(-1)?.result.success, false)
  assert.equal(handlerCalls, 1)

  assert.equal(
    await boundary.dispatchNotification({
      jsonrpc: '2.0',
      method: 'turn/completed',
      params: {
        threadId: handle.threadId,
        turn: { id: handle.turnId, status: 'completed' },
      },
    }),
    false,
  )
  await boundary.dispatchServerRequest({
    ...serverRequest,
    id: 45,
    params: { ...serverRequest.params, callId: 'call.after-complete' },
  })
  assert.equal(boundary.serverResponses.at(-1)?.result.success, false)
  assert.equal(handlerCalls, 1)
  assert.deepEqual(childRejections.at(-1), {
    category: 'no_active_turn',
    threadId: handle.threadId,
    turnId: handle.turnId,
    callId: 'call.after-complete',
    tool: 'rh_mission',
  })

  assert.equal(
    await boundary.dispatchNotification({
      jsonrpc: '2.0',
      method: 'turn/started',
      params: {
        threadId: handle.threadId,
        turn: {
          id: 'turn.gate-a.continuation',
          items: [],
          itemsView: 'notLoaded',
          status: 'inProgress',
          error: null,
          startedAt: 1_723_500_001,
          completedAt: null,
          durationMs: null,
        },
      },
    }),
    false,
  )
  await boundary.dispatchServerRequest({
    ...serverRequest,
    id: 46,
    params: {
      ...serverRequest.params,
      turnId: 'turn.gate-a.continuation',
      callId: 'call.continuation',
    },
  })
  assert.equal(boundary.serverResponses.at(-1)?.result.success, true)
  assert.equal(handlerCalls, 2)
  await boundary.stop()
})

test('native descendant witnesses are content-free, nested, ordered, and cleaned deepest-first', async () => {
  const observedCalls: DynamicToolCall[] = []
  const boundary = new FakeGoalBoundary(
    path.resolve('artifacts', 'disposable', 'goal-boundary-native-witness-test'),
    DISABLED_MCP_INVENTORY,
    async (call) => {
      observedCalls.push(call)
      return { success: true, contentItems: [{ type: 'inputText', text: '{"status":"ok"}' }] }
    },
  )
  const handle = await boundary.startBoundedGoalEpoch(request())
  await boundary.dispatchServerRequest({
    jsonrpc: '2.0',
    id: 601,
    method: 'item/tool/call',
    params: {
      threadId: handle.threadId,
      turnId: handle.turnId,
      callId: 'call.context-commit',
      tool: 'rh_mission',
      namespace: null,
      arguments: { operation: 'context-commit' },
    },
  })

  const childAssignment = 'Perform the bounded child calculation.'
  const nestedAssignment = 'Independently verify the child calculation.'
  const childOutput = 'Child result with exact evidence.'
  const nestedOutput = 'Nested verification result.'
  await spawnNativeWitness(
    boundary,
    handle.threadId,
    handle.turnId,
    'thread.native-child',
    'turn.native-child',
    1,
    'spawn.child',
    childAssignment,
    false,
  )
  await spawnNativeWitness(
    boundary,
    'thread.native-child',
    'turn.native-child',
    'thread.native-grandchild',
    'turn.native-grandchild',
    2,
    'spawn.grandchild',
    nestedAssignment,
  )
  await boundary.completeNativeDescendant('thread.native-grandchild')
  await waitNativeWitness(
    boundary,
    'thread.native-child',
    'turn.native-child',
    ['thread.native-grandchild'],
    'wait.grandchild',
    { 'thread.native-grandchild': nestedOutput },
    1_723_500_601,
  )
  await boundary.completeNativeDescendant('thread.native-child')
  await waitNativeWitness(
    boundary,
    handle.threadId,
    handle.turnId,
    ['thread.native-child'],
    'wait.child',
    { 'thread.native-child': childOutput },
    1_723_500_602,
  )
  await boundary.dispatchServerRequest({
    jsonrpc: '2.0',
    id: 602,
    method: 'item/tool/call',
    params: {
      threadId: handle.threadId,
      turnId: handle.turnId,
      callId: 'call.evidence-ingest',
      tool: 'rh_mission',
      namespace: null,
      arguments: { operation: 'evidence-ingest' },
    },
  })

  const state = await boundary.readGoalEpochState(handle.threadId)
  const expectedAttestationRows = [
    { threadId: handle.threadId, parentThreadId: null, depth: 0, source: 'root' as const },
    {
      threadId: 'thread.native-child',
      parentThreadId: handle.threadId,
      depth: 1,
      source: 'native_descendant' as const,
    },
    {
      threadId: 'thread.native-grandchild',
      parentThreadId: 'thread.native-child',
      depth: 2,
      source: 'native_descendant' as const,
    },
  ]
  assertClosedModelAttestation(state.modelAttestation, expectedAttestationRows, 'active_observation')
  assert.deepEqual(
    state.descendants.map(({ threadId, parentThreadId, depth, activeTurnId, lastCompletedTurn }) => ({
      threadId,
      parentThreadId,
      depth,
      activeTurnId,
      lastCompletedTurn,
    })),
    [
      {
        threadId: 'thread.native-child',
        parentThreadId: handle.threadId,
        depth: 1,
        activeTurnId: null,
        lastCompletedTurn: { turnId: 'turn.native-child', status: 'completed' },
      },
      {
        threadId: 'thread.native-grandchild',
        parentThreadId: 'thread.native-child',
        depth: 2,
        activeTurnId: null,
        lastCompletedTurn: { turnId: 'turn.native-grandchild', status: 'completed' },
      },
    ],
  )
  assert.equal(state.nativeDelegations.length, 2)
  assert.equal(state.descendants.every((descendant) => descendant.archived === false), true)
  const childWitness = state.nativeDelegations[0]!
  const nestedWitness = state.nativeDelegations[1]!
  assert.deepEqual(
    {
      childThreadId: childWitness.childThreadId,
      parentThreadId: childWitness.parentThreadId,
      rootTurnId: childWitness.rootTurnId,
      spawnCallId: childWitness.spawnCallId,
      renderedAssignmentSha256: childWitness.renderedAssignmentSha256,
      outputSha256: childWitness.outputSha256,
      completedAt: childWitness.completedAt,
      turnCount: childWitness.turnCount,
      terminalStatus: childWitness.terminalStatus,
    },
    {
      childThreadId: 'thread.native-child',
      parentThreadId: handle.threadId,
      rootTurnId: handle.turnId,
      spawnCallId: 'spawn.child',
      renderedAssignmentSha256: createHash('sha256').update(childAssignment).digest('hex'),
      outputSha256: createHash('sha256').update(childOutput).digest('hex'),
      completedAt: new Date(1_723_500_602).toISOString(),
      turnCount: 1,
      terminalStatus: 'completed',
    },
  )
  assert.equal(
    nestedWitness.renderedAssignmentSha256,
    createHash('sha256').update(nestedAssignment).digest('hex'),
  )
  assert.equal(nestedWitness.outputSha256, createHash('sha256').update(nestedOutput).digest('hex'))
  assert.equal(JSON.stringify(state).includes(childAssignment), false)
  assert.equal(JSON.stringify(state).includes(childOutput), false)
  const contextOrdinal = observedCalls.find((call) => call.callId === 'call.context-commit')!
    .qualificationEventOrdinal
  const evidenceOrdinal = observedCalls.find((call) => call.callId === 'call.evidence-ingest')!
    .qualificationEventOrdinal
  assert.ok(contextOrdinal < childWitness.spawnEventOrdinal)
  assert.ok(childWitness.spawnEventOrdinal < childWitness.completionEventOrdinal!)
  assert.ok(childWitness.completionEventOrdinal! < evidenceOrdinal)

  boundary.completeGoal()
  const finalized = await boundary.finalizeCompletedGoalEpoch(handle.threadId)
  assertClosedModelAttestation(
    finalized.modelAttestation,
    expectedAttestationRows,
    'terminal_finalization',
  )
  assert.deepEqual(finalized.modelAttestation!.attestations, state.modelAttestation!.attestations)
  assert.ok(
    finalized.modelAttestation!.inventoryCompleteAtEventOrdinal >=
      state.modelAttestation!.inventoryCompleteAtEventOrdinal,
  )
  assert.deepEqual(finalized.nativeDelegations, state.nativeDelegations)
  assert.deepEqual(
    finalized.descendants.map((descendant) => descendant.threadId),
    ['thread.native-child', 'thread.native-grandchild'],
  )
  assert.equal(finalized.descendants.every((descendant) => descendant.archived), true)
  assert.deepEqual(boundary.unarchivedDescendantIds(), [])
  const nestedArchive = boundary.lifecycleEvents.indexOf('archive:thread.native-grandchild')
  const childArchive = boundary.lifecycleEvents.indexOf('archive:thread.native-child')
  const rootArchive = boundary.lifecycleEvents.indexOf(`archive:${handle.threadId}`)
  assert.ok(nestedArchive >= 0 && childArchive > nestedArchive && rootArchive > childArchive)
  await boundary.stop()
})

test('one native wait can attest multiple children and preserves each exact turn count', async () => {
  const boundary = new FakeGoalBoundary(
    path.resolve('artifacts', 'disposable', 'goal-boundary-native-multi-wait-test'),
  )
  const handle = await boundary.startBoundedGoalEpoch(request())
  await spawnNativeWitness(
    boundary,
    handle.threadId,
    handle.turnId,
    'thread.child-a',
    'turn.child-a.1',
    1,
    'spawn.child-a',
    'Calculate branch A.',
  )
  await spawnNativeWitness(
    boundary,
    handle.threadId,
    handle.turnId,
    'thread.child-b',
    'turn.child-b.1',
    1,
    'spawn.child-b',
    'Calculate branch B.',
  )
  await boundary.completeNativeDescendant('thread.child-a')
  await boundary.startNativeDescendantTurn('thread.child-a', 'turn.child-a.2')
  await boundary.completeNativeDescendant('thread.child-a')
  await boundary.completeNativeDescendant('thread.child-b')
  await waitNativeWitness(
    boundary,
    handle.threadId,
    handle.turnId,
    ['thread.child-a', 'thread.child-b'],
    'wait.children',
    {
      'thread.child-a': 'Exact branch A output.',
      'thread.child-b': 'Exact branch B output.',
    },
    1_723_500_900,
  )

  const state = await boundary.readGoalEpochState(handle.threadId)
  assert.notEqual(state.nativeDelegations[0]!.completionEventOrdinal, null)
  assert.equal(
    state.nativeDelegations[1]!.completionEventOrdinal,
    state.nativeDelegations[0]!.completionEventOrdinal,
  )
  assert.deepEqual(
    state.nativeDelegations.map((witness) => ({
      childThreadId: witness.childThreadId,
      turnCount: witness.turnCount,
      terminalStatus: witness.terminalStatus,
    })),
    [
      {
        childThreadId: 'thread.child-a',
        turnCount: 2,
        terminalStatus: 'completed',
      },
      {
        childThreadId: 'thread.child-b',
        turnCount: 1,
        terminalStatus: 'completed',
      },
    ],
  )
  boundary.completeGoal()
  const finalized = await boundary.finalizeCompletedGoalEpoch(handle.threadId)
  assert.deepEqual(finalized.nativeDelegations, state.nativeDelegations)
  assert.deepEqual(boundary.unarchivedDescendantIds(), [])
  await boundary.stop()
})

test('wait-any records a strict completed subset and later attests each remaining child once', async () => {
  const boundary = new FakeGoalBoundary(
    path.resolve('artifacts', 'disposable', 'goal-boundary-native-wait-any-subset-test'),
  )
  const handle = await boundary.startBoundedGoalEpoch(request())
  for (const [childThreadId, callId] of [
    ['thread.child-a', 'spawn.child-a'],
    ['thread.child-b', 'spawn.child-b'],
  ] as const) {
    await spawnNativeWitness(
      boundary,
      handle.threadId,
      handle.turnId,
      childThreadId,
      `turn.${childThreadId}`,
      1,
      callId,
      `Assignment for ${childThreadId}.`,
    )
    await boundary.completeNativeDescendant(childThreadId)
  }

  await waitNativeWitness(
    boundary,
    handle.threadId,
    handle.turnId,
    ['thread.child-a', 'thread.child-b'],
    'wait.any-first',
    { 'thread.child-a': 'First completed output.' },
    1_723_500_910,
    ['thread.child-a'],
  )
  const partial = await boundary.readGoalEpochState(handle.threadId)
  assert.equal(
    partial.nativeDelegations.find((witness) => witness.childThreadId === 'thread.child-a')?.outputSha256,
    createHash('sha256').update('First completed output.').digest('hex'),
  )
  assert.equal(
    partial.nativeDelegations.find((witness) => witness.childThreadId === 'thread.child-b')?.outputSha256,
    null,
  )

  await waitNativeWitness(
    boundary,
    handle.threadId,
    handle.turnId,
    ['thread.child-b'],
    'wait.any-remaining',
    { 'thread.child-b': 'Later completed output.' },
    1_723_500_920,
  )
  const complete = await boundary.readGoalEpochState(handle.threadId)
  const firstOrdinal = complete.nativeDelegations.find(
    (witness) => witness.childThreadId === 'thread.child-a',
  )?.completionEventOrdinal
  const laterOrdinal = complete.nativeDelegations.find(
    (witness) => witness.childThreadId === 'thread.child-b',
  )?.completionEventOrdinal
  assert.ok(firstOrdinal !== null && firstOrdinal !== undefined)
  assert.ok(laterOrdinal !== null && laterOrdinal !== undefined && laterOrdinal > firstOrdinal)
  boundary.completeGoal()
  await boundary.finalizeCompletedGoalEpoch(handle.threadId)
  await boundary.stop()
})

test('native material callback receives exact readable bytes once before stop cleanup', async () => {
  const observations: GoalEpochNativeMaterialObservation[] = []
  let releaseOutput!: () => void
  let outputReached!: () => void
  const outputBlocked = new Promise<void>((resolve) => {
    outputReached = resolve
  })
  const outputReleased = new Promise<void>((resolve) => {
    releaseOutput = resolve
  })
  const boundary = new FakeGoalBoundary(
    path.resolve('artifacts', 'disposable', 'goal-boundary-native-capture-order-test'),
    DISABLED_MCP_INVENTORY,
    async () => ({ success: true, contentItems: [] }),
    {
      useScopedStopCallbacks: true,
      nativeMaterialObservedCallback: async (observation) => {
        observations.push(observation)
        if (observation.materialKind === 'output') {
          outputReached()
          await outputReleased
        }
      },
    },
  )
  const handle = await boundary.startBoundedGoalEpoch(request())
  await spawnNativeWitness(
    boundary,
    handle.threadId,
    handle.turnId,
    'thread.capture-child',
    'turn.capture-child',
    1,
    'spawn.capture-child',
    'Exact readable assignment.',
  )
  await boundary.completeNativeDescendant('thread.capture-child')
  const waitPromise = waitNativeWitness(
    boundary,
    handle.threadId,
    handle.turnId,
    ['thread.capture-child'],
    'wait.capture-child',
    { 'thread.capture-child': 'Exact readable output.' },
    1_723_501_000,
  )
  await outputBlocked
  const stopPromise = boundary.stopBoundedGoalEpoch(handle.threadId, 'operator_stop')
  await new Promise((resolve) => setImmediate(resolve))
  assert.equal(boundary.lifecycleEvents.some((event) => event.startsWith('archive:')), false)
  releaseOutput()
  await waitPromise
  await stopPromise
  assert.deepEqual(
    observations.map(({ materialKind, content, sourceTool }) => ({ materialKind, content, sourceTool })),
    [
      { materialKind: 'assignment', content: 'Exact readable assignment.', sourceTool: 'spawnAgent' },
      { materialKind: 'output', content: 'Exact readable output.', sourceTool: 'wait' },
    ],
  )
  assert.ok(boundary.lifecycleEvents.includes('goal:operator_stop'))
  assert.equal(boundary.lifecycleEvents.includes('fence:operator_stop'), false)
  assert.ok(boundary.lifecycleEvents.some((event) => event.startsWith('archive:')))
  await boundary.stop()
})

test('identical native completion replay is idempotent and adaptive follow-up remains accounted', async () => {
  const observations: GoalEpochNativeMaterialObservation[] = []
  const boundary = new FakeGoalBoundary(
    path.resolve('artifacts', 'disposable', 'goal-boundary-native-adaptive-test'),
    DISABLED_MCP_INVENTORY,
    async () => ({ success: true, contentItems: [] }),
    { nativeMaterialObservedCallback: async (observation) => void observations.push(observation) },
  )
  const handle = await boundary.startBoundedGoalEpoch(request())
  await spawnNativeWitness(
    boundary,
    handle.threadId,
    handle.turnId,
    'thread.adaptive-child',
    'turn.adaptive-child.1',
    1,
    'spawn.adaptive-child',
    'Initial assignment.',
  )
  await boundary.completeNativeDescendant('thread.adaptive-child')
  await waitNativeWitness(
    boundary,
    handle.threadId,
    handle.turnId,
    ['thread.adaptive-child'],
    'wait.adaptive-child.1',
    { 'thread.adaptive-child': 'First output.' },
    1_723_501_100,
  )
  const replayedWait = {
    id: 'wait.adaptive-child.1',
    tool: 'wait',
    status: 'completed',
    senderThreadId: handle.threadId,
    receiverThreadIds: ['thread.adaptive-child'],
    prompt: null,
    model: null,
    reasoningEffort: null,
    agentsStates: { 'thread.adaptive-child': { status: 'completed', message: 'First output.' } },
  }
  await boundary.dispatchCollabItem(
    'item/completed',
    handle.threadId,
    handle.turnId,
    replayedWait,
    1_723_501_100,
  )
  assert.equal(observations.filter((item) => item.materialKind === 'output').length, 1)

  await boundary.dispatchCollabItem('item/started', handle.threadId, handle.turnId, {
    id: 'send.adaptive-child.2',
    tool: 'sendInput',
    status: 'inProgress',
    senderThreadId: handle.threadId,
    receiverThreadIds: ['thread.adaptive-child'],
    prompt: 'Follow-up assignment.',
    model: null,
    reasoningEffort: null,
    agentsStates: {},
  })
  await boundary.dispatchCollabItem('item/completed', handle.threadId, handle.turnId, {
    id: 'send.adaptive-child.2',
    tool: 'sendInput',
    status: 'completed',
    senderThreadId: handle.threadId,
    receiverThreadIds: ['thread.adaptive-child'],
    prompt: 'Follow-up assignment.',
    model: null,
    reasoningEffort: null,
    agentsStates: { 'thread.adaptive-child': { status: 'running', message: null } },
  })
  await boundary.startNativeDescendantTurn('thread.adaptive-child', 'turn.adaptive-child.2')
  await boundary.completeNativeDescendant('thread.adaptive-child')
  await waitNativeWitness(
    boundary,
    handle.threadId,
    handle.turnId,
    ['thread.adaptive-child'],
    'wait.adaptive-child.2',
    { 'thread.adaptive-child': 'Second output.' },
    1_723_501_200,
  )
  const state = await boundary.readGoalEpochState(handle.threadId)
  const delegation = state.nativeDelegations[0]!
  assert.equal(delegation.assignmentObservationIds.length, 2)
  assert.equal(delegation.outputObservationIds.length, 2)
  assert.equal(delegation.adaptiveInteractionCount, 4)
  assert.equal(state.nativeMaterialObservations.length, 4)
  assert.equal(state.nativeMaterialObservations.every((receipt) => receipt.custodyStatus === 'delivered'), true)
  assert.deepEqual(
    observations.map((item) => item.content),
    ['Initial assignment.', 'First output.', 'Follow-up assignment.', 'Second output.'],
  )
  boundary.completeGoal()
  await boundary.finalizeCompletedGoalEpoch(handle.threadId)
  await boundary.stop()
})

test('native wait rejects unknown and contradictory completion statuses', async () => {
  for (const variant of ['unknown', 'contradictory'] as const) {
    const boundary = new FakeGoalBoundary(
      path.resolve('artifacts', 'disposable', `goal-boundary-native-wait-${variant}-test`),
    )
    const violations: any[] = []
    boundary.on('qualification-protocol-violation', (event) => violations.push(event))
    const handle = await boundary.startBoundedGoalEpoch(request())
    await spawnNativeWitness(
      boundary,
      handle.threadId,
      handle.turnId,
      'thread.child',
      'turn.child',
      1,
      'spawn.child',
      'One-shot child assignment.',
    )
    await boundary.completeNativeDescendant('thread.child')
    await boundary.dispatchCollabItem('item/started', handle.threadId, handle.turnId, {
      id: 'wait.first',
      tool: 'wait',
      status: 'inProgress',
      senderThreadId: handle.threadId,
      receiverThreadIds: ['thread.child'],
      prompt: null,
      model: null,
      reasoningEffort: null,
      agentsStates: {},
    })
    const receiverThreadId = variant === 'unknown' ? 'thread.unknown' : 'thread.child'
    await boundary.dispatchCollabItem('item/completed', handle.threadId, handle.turnId, {
      id: 'wait.first',
      tool: 'wait',
      status: variant === 'contradictory' ? 'failed' : 'completed',
      senderThreadId: handle.threadId,
      receiverThreadIds: [receiverThreadId],
      prompt: null,
      model: null,
      reasoningEffort: null,
      agentsStates: {
        [receiverThreadId]: {
          status: variant === 'contradictory' ? 'errored' : 'completed',
          message: variant === 'contradictory' ? 'Failure output.' : 'Unknown output.',
        },
      },
    })
    await boundary.waitForFatalBoundaryFence()
    assert.equal(violations.at(-1)?.category, 'invalid_native_delegation_witness')
    await boundary.stop()
  }
})

test('a descendant rh_mission request is rejected before the handler and terminates the owning Goal', async () => {
  let handlerCalls = 0
  const boundary = new FakeGoalBoundary(
    path.resolve('artifacts', 'disposable', 'goal-boundary-descendant-tool-fence-test'),
    DISABLED_MCP_INVENTORY,
    async () => {
      handlerCalls += 1
      return { success: true, contentItems: [] }
    },
  )
  const violations: any[] = []
  boundary.on('qualification-protocol-violation', (event) => violations.push(event))
  const handle = await boundary.startBoundedGoalEpoch(request())
  await boundary.startNativeDescendant(
    'thread.native-child',
    handle.threadId,
    1,
    'turn.native-child',
  )
  await boundary.dispatchServerRequest({
    jsonrpc: '2.0',
    id: 603,
    method: 'item/tool/call',
    params: {
      threadId: 'thread.native-child',
      turnId: 'turn.native-child',
      callId: 'call.child-authority-leak',
      tool: 'rh_mission',
      namespace: null,
      arguments: { operation: 'status' },
    },
  })
  assert.equal(boundary.serverResponses.at(-1)?.result.success, false)
  assert.equal(handlerCalls, 0)
  await boundary.waitForFatalBoundaryFence()
  assert.equal(violations.at(-1)?.category, 'descendant_dynamic_tool_authority_leak')
  const responseIndex = boundary.lifecycleEvents.indexOf('response:603')
  const fenceIndex = boundary.lifecycleEvents.indexOf('goal:boundary_failure')
  assert.ok(responseIndex >= 0 && fenceIndex > responseIndex)
  await boundary.stop()
})

test('native descendant active status binds its exact persisted turn before live start', async () => {
  const boundary = new FakeGoalBoundary(
    path.resolve('artifacts', 'disposable', 'goal-boundary-descendant-status-before-start-test'),
  )
  const violations: any[] = []
  boundary.on('qualification-protocol-violation', (event) => violations.push(event))
  const handle = await boundary.startBoundedGoalEpoch(request())
  const child = boundary.nativeDescendantThread('thread.child', handle.threadId, 1)
  setFakeDescendantAgentIdentity(child, { agentRole: 'constructive researcher' })
  boundary.persistNativeDescendant(child, 'turn.child')

  assert.equal(
    await boundary.dispatchNotification({
      jsonrpc: '2.0',
      method: 'thread/status/changed',
      params: { threadId: child.id, status: 'active' },
    }),
    true,
  )
  assert.equal(
    await boundary.dispatchNotification({
      jsonrpc: '2.0',
      method: 'thread/started',
      params: { thread: child },
    }),
    true,
  )
  assert.equal(
    await boundary.dispatchNotification({
      jsonrpc: '2.0',
      method: 'turn/started',
      params: {
        threadId: child.id,
        turn: {
          id: 'turn.child',
          items: [],
          itemsView: 'notLoaded',
          status: 'inProgress',
          error: null,
          startedAt: 1_723_500_101,
          completedAt: null,
          durationMs: null,
        },
      },
    }),
    true,
  )
  assert.deepEqual(violations, [])
  assert.equal(
    boundary.calls.filter(
      (call) =>
        call.method === 'thread/read' &&
        call.params.threadId === child.id &&
        call.params.includeTurns === true,
    ).length,
    1,
  )
  assert.equal(
    boundary.calls.filter(
      (call) => call.method === 'thread/resume' && call.params.threadId === child.id,
    ).length,
    2,
  )
  await boundary.completeNativeDescendant(child.id)
  await boundary.stop()
})

test('pre-turn non-active status yields to durable spawn binding across both mission .4 projection orderings', async () => {
  for (const variant of ['read_rejected_before_resume', 'resume_rejected_after_read'] as const) {
    const childThreadId = `thread.pre-turn-${variant}`
    const boundary = new FakeGoalBoundary(
      path.resolve('artifacts', 'disposable', `goal-boundary-pre-turn-${variant}-test`),
      DISABLED_MCP_INVENTORY,
      async () => ({ success: true, contentItems: [] }),
      variant === 'read_rejected_before_resume'
        ? {
            preInventoryLifecycleReadOverridesByThreadId: {
              [childThreadId]: { threadSource: null },
            },
          }
        : {
            preInventoryResumeThreadOverridesByThreadId: {
              [childThreadId]: { threadSource: null },
            },
          },
    )
    const violations: any[] = []
    boundary.on('qualification-protocol-violation', (event) => violations.push(event))
    const handle = await boundary.startBoundedGoalEpoch(request())
    const prompt = `[RH_ROLE:constructive] exact ${variant} assignment`
    const callId = `spawn.${variant}`
    const turnId = `turn.${variant}`
    await boundary.dispatchCollabItem('item/started', handle.threadId, handle.turnId, {
      id: callId,
      tool: 'spawnAgent',
      status: 'inProgress',
      senderThreadId: handle.threadId,
      receiverThreadIds: [],
      prompt,
      model: null,
      reasoningEffort: null,
      agentsStates: {},
    })
    const child = boundary.nativeDescendantThread(childThreadId, handle.threadId, 1)
    boundary.persistNativeDescendant(child, turnId)

    await Promise.all([
      boundary.dispatchQueuedQualificationMessage({
        jsonrpc: '2.0',
        method: 'thread/status/changed',
        params: { threadId: child.id, status: 'idle' },
      }),
      boundary.dispatchQueuedQualificationMessage({
        jsonrpc: '2.0',
        method: 'item/completed',
        params: {
          threadId: handle.threadId,
          turnId: handle.turnId,
          completedAtMs: 1_723_500_500,
          item: {
            type: 'collabAgentToolCall',
            id: callId,
            tool: 'spawnAgent',
            status: 'completed',
            senderThreadId: handle.threadId,
            receiverThreadIds: [child.id],
            prompt,
            model: null,
            reasoningEffort: null,
            agentsStates: { [child.id]: { status: 'running', message: null } },
          },
        },
      }),
      boundary.dispatchQueuedQualificationMessage({
        jsonrpc: '2.0',
        method: 'thread/status/changed',
        params: { threadId: child.id, status: 'active' },
      }),
      boundary.dispatchQueuedQualificationMessage({
        jsonrpc: '2.0',
        method: 'turn/started',
        params: {
          threadId: child.id,
          turn: {
            id: turnId,
            items: [],
            itemsView: 'notLoaded',
            status: 'inProgress',
            error: null,
            startedAt: 1_723_500_101,
            completedAt: null,
            durationMs: null,
          },
        },
      }),
    ])

    assert.deepEqual(violations, [])
    assert.deepEqual(
      boundary.calls
        .filter((call) => call.method === 'thread/read' && call.params.threadId === child.id)
        .map((call) => call.params.includeTurns),
      [true],
    )
    assert.equal(
      boundary.calls.filter(
        (call) => call.method === 'thread/resume' && call.params.threadId === child.id,
      ).length,
      2,
    )
    const state = await boundary.readGoalEpochState(handle.threadId)
    assert.equal(state.nativeDelegations[0]?.turnCount, 1)
    assert.equal(state.descendants[0]?.activeTurnId, turnId)
    await boundary.completeNativeDescendant(child.id)
    await boundary.stop()
  }
})

test('native descendant lifecycle read retries a transient identity representation before binding the exact turn', async () => {
  const childThreadId = 'thread.transient-lifecycle-read-child'
  const boundary = new FakeGoalBoundary(
    path.resolve('artifacts', 'disposable', 'goal-boundary-descendant-transient-lifecycle-read-test'),
    DISABLED_MCP_INVENTORY,
    async () => ({ success: true, contentItems: [] }),
    {
      transientLifecycleReadOverridesByThreadId: {
        [childThreadId]: { threadSource: null },
      },
    },
  )
  const violations: any[] = []
  boundary.on('qualification-protocol-violation', (event) => violations.push(event))
  const handle = await boundary.startBoundedGoalEpoch(request())
  const child = boundary.nativeDescendantThread(childThreadId, handle.threadId, 1)
  boundary.persistNativeDescendant(child, 'turn.transient-lifecycle-read-child')

  assert.equal(
    await boundary.dispatchNotification({
      jsonrpc: '2.0',
      method: 'thread/started',
      params: { thread: child },
    }),
    true,
  )

  assert.equal(
    await boundary.dispatchNotification({
      jsonrpc: '2.0',
      method: 'thread/status/changed',
      params: { threadId: child.id, status: 'active' },
    }),
    true,
  )
  assert.equal(
    await boundary.dispatchNotification({
      jsonrpc: '2.0',
      method: 'turn/started',
      params: {
        threadId: child.id,
        turn: {
          id: 'turn.transient-lifecycle-read-child',
          items: [],
          itemsView: 'notLoaded',
          status: 'inProgress',
          error: null,
          startedAt: 1_723_500_101,
          completedAt: null,
          durationMs: null,
        },
      },
    }),
    true,
  )

  assert.deepEqual(violations, [])
  assert.equal(
    boundary.calls.filter(
      (call) => call.method === 'thread/read' && call.params.threadId === child.id,
    ).length,
    2,
  )
  const state = await boundary.readGoalEpochState(handle.threadId)
  assert.equal(state.descendants[0]?.activeTurnId, 'turn.transient-lifecycle-read-child')
  await boundary.completeNativeDescendant(child.id)
  const completedState = await boundary.readGoalEpochState(handle.threadId)
  assert.deepEqual(completedState.descendants[0]?.lastCompletedTurn, {
    turnId: 'turn.transient-lifecycle-read-child',
    status: 'completed',
  })
  await boundary.stop()
})

test('active model attestation waits for a transient descendant relation projection lag', async () => {
  const boundary = new FakeGoalBoundary(
    path.resolve('artifacts', 'disposable', 'goal-boundary-transient-attestation-inventory-test'),
    DISABLED_MCP_INVENTORY,
    async () => ({ success: true, contentItems: [] }),
    { materializeHiddenDescendantRelationOnWorkspaceInventory: true },
  )
  const handle = await boundary.startBoundedGoalEpoch(request())
  const child = boundary.nativeDescendantThread('thread.transient-attestation-child', handle.threadId, 1)
  boundary.loadNativeDescendantBeforeStateDbRelation(child, 'turn.transient-attestation-child', true)
  await boundary.dispatchNotification({
    jsonrpc: '2.0',
    method: 'thread/started',
    params: { thread: child },
  })
  await boundary.dispatchNotification({
    jsonrpc: '2.0',
    method: 'thread/status/changed',
    params: { threadId: child.id, status: { type: 'active', activeFlags: [] } },
  })

  const state = await boundary.readGoalEpochState(handle.threadId)

  assert.deepEqual(state.descendants.map((descendant) => descendant.threadId), [child.id])
  assert.equal(state.modelAttestation?.discoveredDescendantCount, 1)
  assert.equal(state.modelAttestation?.attestedDescendantCount, 1)
  assert.ok(
    boundary.calls.filter(
      (call) => call.method === 'thread/list' && call.params.ancestorThreadId === handle.threadId,
    ).length >= 5,
  )
  await boundary.completeNativeDescendant(child.id)
  await boundary.stop()
})

test('active model attestation still rejects a persistent descendant relation projection mismatch', async () => {
  const boundary = new FakeGoalBoundary(
    path.resolve('artifacts', 'disposable', 'goal-boundary-persistent-attestation-inventory-test'),
  )
  const handle = await boundary.startBoundedGoalEpoch(request())
  const child = boundary.nativeDescendantThread('thread.persistent-attestation-child', handle.threadId, 1)
  boundary.loadNativeDescendantBeforeStateDbRelation(child, 'turn.persistent-attestation-child', true)
  await boundary.dispatchNotification({
    jsonrpc: '2.0',
    method: 'thread/started',
    params: { thread: child },
  })
  await boundary.dispatchNotification({
    jsonrpc: '2.0',
    method: 'thread/status/changed',
    params: { threadId: child.id, status: 'active' },
  })

  await assert.rejects(
    boundary.readGoalEpochState(handle.threadId),
    /RH cognitive execution attestation does not account for the exact bounded Goal subtree/,
  )

  boundary.exposeNativeDescendantStateDbRelation(child.id)
  await boundary.completeNativeDescendant(child.id)
  await boundary.stop()
})

test('Goal containment keeps an interrupted descendant turn bound through its exact completion', async () => {
  const boundary = new FakeGoalBoundary(
    path.resolve('artifacts', 'disposable', 'goal-boundary-descendant-interrupt-completion-test'),
    DISABLED_MCP_INVENTORY,
    async () => ({ success: true, contentItems: [] }),
    { deferDescendantInterruptCompletionUntilRootInterrupt: true },
  )
  const violations: any[] = []
  boundary.on('qualification-protocol-violation', (event) => violations.push(event))
  const handle = await boundary.startBoundedGoalEpoch(request())
  const child = boundary.nativeDescendantThread('thread.interrupted-during-containment', handle.threadId, 1)
  await boundary.startNativeDescendant(child.id, handle.threadId, 1, 'turn.interrupted-during-containment')

  const stopped = await boundary.stopBoundedGoalEpoch(handle.threadId, 'operator_stop')

  assert.deepEqual(violations, [])
  assert.equal(stopped.goalCleared, true)
  const childInterrupt = boundary.lifecycleEvents.indexOf(`interrupt:${child.id}`)
  const rootInterrupt = boundary.lifecycleEvents.indexOf(`interrupt:${handle.threadId}`)
  assert.ok(childInterrupt >= 0 && rootInterrupt > childInterrupt)
  await boundary.stop()
})

test('native descendant active status recovers a missed start before interrupted completion', async () => {
  const boundary = new FakeGoalBoundary(
    path.resolve('artifacts', 'disposable', 'goal-boundary-descendant-missed-start-interrupted-test'),
  )
  const violations: any[] = []
  boundary.on('qualification-protocol-violation', (event) => violations.push(event))
  const handle = await boundary.startBoundedGoalEpoch(request())
  const child = boundary.nativeDescendantThread('thread.missed-interrupted', handle.threadId, 1)
  boundary.persistNativeDescendant(child, 'turn.missed-interrupted')

  assert.equal(
    await boundary.dispatchNotification({
      jsonrpc: '2.0',
      method: 'thread/status/changed',
      params: { threadId: child.id, status: { type: 'active', activeFlags: [] } },
    }),
    true,
  )
  await boundary.completeNativeDescendant(child.id, 'interrupted')

  assert.deepEqual(violations, [])
  const state = await boundary.readGoalEpochState(handle.threadId)
  assert.equal(state.descendants[0]?.activeTurnId, null)
  assert.deepEqual(state.descendants[0]?.lastCompletedTurn, {
    turnId: 'turn.missed-interrupted',
    status: 'interrupted',
  })
  await boundary.stop()
})

test('native descendant active status recovers a missed start before completed completion', async () => {
  const boundary = new FakeGoalBoundary(
    path.resolve('artifacts', 'disposable', 'goal-boundary-descendant-missed-start-completed-test'),
  )
  const violations: any[] = []
  boundary.on('qualification-protocol-violation', (event) => violations.push(event))
  const handle = await boundary.startBoundedGoalEpoch(request())
  const child = boundary.nativeDescendantThread('thread.missed-completed', handle.threadId, 1)
  boundary.persistNativeDescendant(child, 'turn.missed-completed')

  assert.equal(
    await boundary.dispatchNotification({
      jsonrpc: '2.0',
      method: 'thread/status/changed',
      params: { threadId: child.id, status: 'active' },
    }),
    true,
  )
  await boundary.completeNativeDescendant(child.id)

  assert.deepEqual(violations, [])
  const state = await boundary.readGoalEpochState(handle.threadId)
  assert.equal(state.descendants[0]?.activeTurnId, null)
  assert.deepEqual(state.descendants[0]?.lastCompletedTurn, {
    turnId: 'turn.missed-completed',
    status: 'completed',
  })
  await boundary.stop()
})

test('native descendant active status rejects an absent or conflicting current turn', async () => {
  for (const variant of ['absent', 'conflicting'] as const) {
    const boundary = new FakeGoalBoundary(
      path.resolve('artifacts', 'disposable', `goal-boundary-descendant-active-${variant}-test`),
    )
    const violations: any[] = []
    boundary.on('qualification-protocol-violation', (event) => violations.push(event))
    const handle = await boundary.startBoundedGoalEpoch(request())
    const child = boundary.nativeDescendantThread(`thread.active-${variant}`, handle.threadId, 1)
    if (variant === 'absent') {
      boundary.persistNativeDescendant(child, `turn.active-${variant}`)
      boundary.setNativeDescendantTurnForTest(child.id, null, null)
    } else {
      await boundary.startNativeDescendant(child.id, handle.threadId, 1, 'turn.active-original')
      boundary.setNativeDescendantTurnForTest(child.id, 'turn.active-conflicting', 'inProgress')
    }

    assert.equal(
      await boundary.dispatchNotification({
        jsonrpc: '2.0',
        method: 'thread/status/changed',
        params: { threadId: child.id, status: 'active' },
      }),
      true,
    )
    await boundary.waitForFatalBoundaryFence()
    assert.equal(violations.at(-1)?.category, 'descendant_active_turn_reconciliation_failed')
    await boundary.stop()
  }
})

test('native descendant normal ordered start and completion path is unchanged', async () => {
  const boundary = new FakeGoalBoundary(
    path.resolve('artifacts', 'disposable', 'goal-boundary-descendant-normal-ordered-test'),
  )
  const violations: any[] = []
  boundary.on('qualification-protocol-violation', (event) => violations.push(event))
  const handle = await boundary.startBoundedGoalEpoch(request())

  await boundary.startNativeDescendant('thread.normal-ordered', handle.threadId, 1, 'turn.normal-ordered')
  assert.equal(
    boundary.calls.some(
      (call) =>
        call.method === 'thread/read' &&
        call.params.threadId === 'thread.normal-ordered' &&
        call.params.includeTurns === true,
    ),
    false,
  )
  await boundary.completeNativeDescendant('thread.normal-ordered')

  assert.deepEqual(violations, [])
  const state = await boundary.readGoalEpochState(handle.threadId)
  assert.deepEqual(state.descendants[0]?.lastCompletedTurn, {
    turnId: 'turn.normal-ordered',
    status: 'completed',
  })
  await boundary.stop()
})

test('native descendant lifecycle still rejects a persistent unrelated exact thread-read envelope', async () => {
  const childThreadId = 'thread.unrelated-read'
  const unrelatedCwd = path.resolve(
    'artifacts',
    'disposable',
    'goal-boundary-descendant-unrelated-read-outside',
  )
  const boundary = new FakeGoalBoundary(
    path.resolve('artifacts', 'disposable', 'goal-boundary-descendant-unrelated-read-test'),
    DISABLED_MCP_INVENTORY,
    async () => ({ success: true, contentItems: [] }),
    {
      preInventoryLifecycleReadOverridesByThreadId: {
        [childThreadId]: { cwd: unrelatedCwd },
      },
    },
  )
  const violations: any[] = []
  boundary.on('qualification-protocol-violation', (event) => violations.push(event))
  const handle = await boundary.startBoundedGoalEpoch(request())
  const child = boundary.nativeDescendantThread(childThreadId, handle.threadId, 1)
  boundary.persistNativeDescendant(child, 'turn.unrelated-read')
  assert.equal(
    await boundary.dispatchNotification({
      jsonrpc: '2.0',
      method: 'thread/started',
      params: { thread: child },
    }),
    true,
  )
  assert.equal(
    await boundary.dispatchNotification({
      jsonrpc: '2.0',
      method: 'thread/status/changed',
      params: { threadId: child.id, status: 'active' },
    }),
    true,
  )
  await boundary.waitForFatalBoundaryFence()
  assert.equal(violations.at(-1)?.category, 'descendant_identity_reconciliation_failed')
  assert.equal(
    boundary.calls.some(
      (call) =>
        call.method === 'thread/read' &&
        call.params.threadId === child.id &&
        call.params.includeTurns === true,
    ),
    true,
  )
  assert.ok(
    boundary.calls.filter(
      (call) =>
        call.method === 'thread/read' &&
        call.params.threadId === child.id &&
        call.params.includeTurns === true,
    ).length > 1,
  )
  assert.equal(
    boundary.calls.filter(
      (call) => call.method === 'thread/resume' && call.params.threadId === child.id,
    ).length,
    1,
  )
  await boundary.stop()
})

test('native descendant live identity rejects invalid official metadata types and top-level mirrors', async () => {
  const variants: readonly {
    name: string
    mutate: (thread: any) => void
  }[] = [
    { name: 'path-type', mutate: (thread) => setFakeDescendantAgentIdentity(thread, { agentPath: 7 }) },
    { name: 'path-empty', mutate: (thread) => setFakeDescendantAgentIdentity(thread, { agentPath: ' ' }) },
    {
      name: 'nickname-type',
      mutate: (thread) => setFakeDescendantAgentIdentity(thread, { agentNickname: null }),
    },
    {
      name: 'nickname-empty',
      mutate: (thread) => setFakeDescendantAgentIdentity(thread, { agentNickname: ' ' }),
    },
    { name: 'role-type', mutate: (thread) => setFakeDescendantAgentIdentity(thread, { agentRole: 7 }) },
    { name: 'role-empty', mutate: (thread) => setFakeDescendantAgentIdentity(thread, { agentRole: ' ' }) },
    { name: 'nickname-mirror', mutate: (thread) => void (thread.agentNickname = 'Gauss the 2nd') },
    {
      name: 'role-mirror',
      mutate: (thread) => {
        thread.source.subAgent.thread_spawn.agent_role = 'hostile reviewer'
      },
    },
  ]
  for (const variant of variants) {
    const boundary = new FakeGoalBoundary(
      path.resolve('artifacts', 'disposable', `goal-boundary-descendant-live-${variant.name}-test`),
    )
    const violations: any[] = []
    boundary.on('qualification-protocol-violation', (event) => violations.push(event))
    const handle = await boundary.startBoundedGoalEpoch(request())
    const child = boundary.nativeDescendantThread('thread.child', handle.threadId, 1)
    variant.mutate(child)
    await boundary.dispatchNotification({
      jsonrpc: '2.0',
      method: 'thread/started',
      params: { thread: child },
    })
    await boundary.waitForFatalBoundaryFence()
    assert.equal(violations.at(-1)?.category, 'descendant_thread_started_with_invalid_envelope')
    await boundary.stop()
  }
})

test('native descendant identity is immutable across repeated live and state-DB observations', async () => {
  const variants = [
    { name: 'path', identity: { agentPath: '/root/different-worker' } },
    { name: 'nickname', identity: { agentNickname: 'Gauss the 2nd' } },
    { name: 'role', identity: { agentRole: 'hostile reviewer' } },
  ] as const
  for (const representation of ['live', 'state-db'] as const) {
    for (const variant of variants) {
      const boundary = new FakeGoalBoundary(
        path.resolve(
          'artifacts',
          'disposable',
          `goal-boundary-descendant-${representation}-${variant.name}-drift-test`,
        ),
      )
      const violations: any[] = []
      boundary.on('qualification-protocol-violation', (event) => violations.push(event))
      const handle = await boundary.startBoundedGoalEpoch(request())
      const child = boundary.nativeDescendantThread('thread.child', handle.threadId, 1)
      boundary.persistNativeDescendant(child, 'turn.child')
      await boundary.dispatchNotification({
        jsonrpc: '2.0',
        method: 'thread/started',
        params: { thread: child },
      })
      if (representation === 'live') {
        const changedLiveChild = structuredClone(child)
        setFakeDescendantAgentIdentity(changedLiveChild, variant.identity)
        await boundary.dispatchNotification({
          jsonrpc: '2.0',
          method: 'thread/started',
          params: { thread: changedLiveChild },
        })
        await boundary.waitForFatalBoundaryFence()
        assert.equal(violations.at(-1)?.category, 'descendant_thread_started_with_invalid_envelope')
      } else {
        setFakeDescendantAgentIdentity(child, variant.identity)
        await assert.rejects(
          boundary.readGoalEpochState(handle.threadId),
          /qualification descendant identity changed after it was bound/,
        )
        setFakeDescendantAgentIdentity(child, {
          agentPath: FAKE_DESCENDANT_AGENT_PATH,
          agentNickname: FAKE_DESCENDANT_AGENT_NICKNAME,
          agentRole: FAKE_DESCENDANT_AGENT_ROLE,
        })
      }
      await boundary.stop()
    }
  }
})

test('thread resume rejects descendant path, nickname, or role drift while preserving stored identity', async () => {
  const variants = [
    { name: 'path', identity: { agentPath: '/root/different-worker' } },
    { name: 'nickname', identity: { agentNickname: 'Gauss the 2nd' } },
    { name: 'role', identity: { agentRole: 'hostile reviewer' } },
  ] as const
  for (const variant of variants) {
    const behavior: FakeBehavior = {}
    const boundary = new FakeGoalBoundary(
      path.resolve('artifacts', 'disposable', `goal-boundary-descendant-resume-${variant.name}-test`),
      DISABLED_MCP_INVENTORY,
      async () => ({ success: true, contentItems: [] }),
      behavior,
    )
    const violations: any[] = []
    boundary.on('qualification-protocol-violation', (event) => violations.push(event))
    const handle = await boundary.startBoundedGoalEpoch(request())
    await boundary.startNativeDescendant('thread.child', handle.threadId, 1, 'turn.child.1')
    await boundary.completeNativeDescendant('thread.child')
    const resumedThread = boundary.nativeDescendantThread('thread.child', handle.threadId, 1)
    setFakeDescendantAgentIdentity(resumedThread, variant.identity)
    behavior.resumeThreadOverridesByThreadId = {
      'thread.child': {
        source: resumedThread.source,
        agentNickname: resumedThread.agentNickname,
        agentRole: resumedThread.agentRole,
      },
    }
    await boundary.startNativeDescendantTurn('thread.child', 'turn.child.2')
    await boundary.waitForFatalBoundaryFence()
    assert.equal(violations.at(-1)?.category, 'goal_turn_started_without_sol_ultra_attestation')
    await boundary.stop()
  }
})

test('native descendant start fails closed on any resumed model or reasoning-effort mismatch', async () => {
  for (const variant of [
    { name: 'model', override: { model: 'gpt-5.6-codex' } },
    { name: 'reasoning-effort', override: { reasoningEffort: 'high' } },
  ] as const) {
    const boundary = new FakeGoalBoundary(
      path.resolve('artifacts', 'disposable', `goal-boundary-descendant-${variant.name}-mismatch-test`),
      DISABLED_MCP_INVENTORY,
      async () => ({ success: true, contentItems: [] }),
      { resumeOverridesByThreadId: { 'thread.child': variant.override } },
    )
    const violations: any[] = []
    boundary.on('qualification-protocol-violation', (event) => violations.push(event))
    const handle = await boundary.startBoundedGoalEpoch(request())
    await boundary.startNativeDescendant('thread.child', handle.threadId, 1, 'turn.child')
    await boundary.waitForFatalBoundaryFence()
    assert.equal(violations.at(-1)?.category, 'descendant_thread_started_with_invalid_envelope')
    assert.equal(boundary.isReady(), false)
    await boundary.stop()
  }
})

test('every continued root turn is re-attested and a drifted session is fenced before admission', async () => {
  const behavior: FakeBehavior = {}
  const boundary = new FakeGoalBoundary(
    path.resolve('artifacts', 'disposable', 'goal-boundary-root-continuation-attestation-test'),
    DISABLED_MCP_INVENTORY,
    async () => ({ success: true, contentItems: [] }),
    behavior,
  )
  const violations: any[] = []
  boundary.on('qualification-protocol-violation', (event) => violations.push(event))
  const handle = await boundary.startBoundedGoalEpoch(request())
  await boundary.dispatchNotification({
    jsonrpc: '2.0',
    method: 'turn/completed',
    params: { threadId: handle.threadId, turn: { id: handle.turnId, status: 'completed' } },
  })
  behavior.resumeOverridesByThreadId = {
    [handle.threadId]: { reasoningEffort: 'high' },
  }
  await boundary.dispatchNotification({
    jsonrpc: '2.0',
    method: 'turn/started',
    params: {
      threadId: handle.threadId,
      turn: {
        id: 'turn.gate-a.continued',
        items: [],
        itemsView: 'notLoaded',
        status: 'inProgress',
        error: null,
        startedAt: 1_723_500_999,
        completedAt: null,
        durationMs: null,
      },
    },
  })
  await boundary.waitForFatalBoundaryFence()
  assert.equal(violations.at(-1)?.category, 'goal_turn_started_without_sol_ultra_attestation')
  assert.equal(boundary.isReady(), false)
  await boundary.stop()
})

test('native spawn completion must preserve the exact canonical assignment text', async () => {
  const boundary = new FakeGoalBoundary(
    path.resolve('artifacts', 'disposable', 'goal-boundary-descendant-spawn-prompt-test'),
  )
  const violations: any[] = []
  boundary.on('qualification-protocol-violation', (event) => violations.push(event))
  const handle = await boundary.startBoundedGoalEpoch(request())
  await boundary.dispatchCollabItem('item/started', handle.threadId, handle.turnId, {
    id: 'spawn.changed-prompt',
    tool: 'spawnAgent',
    status: 'inProgress',
    senderThreadId: handle.threadId,
    receiverThreadIds: [],
    prompt: 'original assignment',
    model: null,
    reasoningEffort: null,
    agentsStates: {},
  })
  await boundary.startNativeDescendant('thread.child', handle.threadId, 1, 'turn.child')
  await boundary.dispatchCollabItem('item/completed', handle.threadId, handle.turnId, {
    id: 'spawn.changed-prompt',
    tool: 'spawnAgent',
    status: 'completed',
    senderThreadId: handle.threadId,
    receiverThreadIds: ['thread.child'],
    prompt: 'changed assignment',
    model: null,
    reasoningEffort: null,
    agentsStates: { 'thread.child': { status: 'running', message: null } },
  })
  await boundary.waitForFatalBoundaryFence()
  assert.equal(violations.at(-1)?.category, 'invalid_native_delegation_witness')
  await boundary.stop()
})

test('native spawn metadata cannot escape the inherited Sol Ultra session', async () => {
  for (const variant of [
    { name: 'model', model: 'gpt-5.6-sol', reasoningEffort: null },
    { name: 'reasoning-effort', model: null, reasoningEffort: 'ultra' },
  ] as const) {
    const boundary = new FakeGoalBoundary(
      path.resolve('artifacts', 'disposable', `goal-boundary-native-spawn-${variant.name}-override-test`),
    )
    const violations: any[] = []
    boundary.on('qualification-protocol-violation', (event) => violations.push(event))
    const handle = await boundary.startBoundedGoalEpoch(request())
    await boundary.dispatchCollabItem('item/started', handle.threadId, handle.turnId, {
      id: `spawn.${variant.name}`,
      tool: 'spawnAgent',
      status: 'inProgress',
      senderThreadId: handle.threadId,
      receiverThreadIds: [],
      prompt: 'No override is permitted.',
      model: variant.model,
      reasoningEffort: variant.reasoningEffort,
      agentsStates: {},
    })
    await boundary.waitForFatalBoundaryFence()
    assert.equal(violations.at(-1)?.category, 'invalid_native_delegation_witness')
    assert.equal(boundary.calls.some((call) => call.method === 'thread/start' && call.params.parentThreadId), false)
    await boundary.stop()
  }
})

test('native descendant reassignment through sendInput or resumeAgent fails closed', async () => {
  for (const tool of ['sendInput', 'resumeAgent'] as const) {
    const boundary = new FakeGoalBoundary(
      path.resolve('artifacts', 'disposable', `goal-boundary-descendant-${tool}-test`),
    )
    const violations: any[] = []
    boundary.on('qualification-protocol-violation', (event) => violations.push(event))
    const handle = await boundary.startBoundedGoalEpoch(request())
    await boundary.startNativeDescendant('thread.child', handle.threadId, 1, 'turn.child')
    await boundary.dispatchCollabItem('item/started', handle.threadId, handle.turnId, {
      id: `call.${tool}`,
      tool,
      status: 'inProgress',
      senderThreadId: handle.threadId,
      receiverThreadIds: ['thread.child'],
      prompt: tool === 'sendInput' ? 'changed assignment' : null,
      model: null,
      reasoningEffort: null,
      agentsStates: {},
    })
    await boundary.waitForFatalBoundaryFence()
    assert.equal(violations.at(-1)?.category, 'invalid_native_delegation_witness')
    await boundary.stop()
  }
})

test('qualification notification reconciliation preserves wire order for a descendant lifecycle', async () => {
  const boundary = new FakeGoalBoundary(
    path.resolve('artifacts', 'disposable', 'goal-boundary-descendant-notification-queue-test'),
  )
  const violations: any[] = []
  boundary.on('qualification-protocol-violation', (event) => violations.push(event))
  const handle = await boundary.startBoundedGoalEpoch(request())
  const childThread = boundary.nativeDescendantThread('thread.queued-child', handle.threadId, 1)
  boundary.persistNativeDescendant(childThread, 'turn.queued-child')
  const startedAt = 1_723_500_800
  await Promise.all([
    boundary.dispatchQueuedQualificationMessage({
      jsonrpc: '2.0',
      method: 'thread/started',
      params: { thread: childThread },
    }),
    boundary.dispatchQueuedQualificationMessage({
      jsonrpc: '2.0',
      method: 'turn/started',
      params: {
        threadId: childThread.id,
        turn: {
          id: 'turn.queued-child',
          items: [],
          itemsView: 'notLoaded',
          status: 'inProgress',
          error: null,
          startedAt,
          completedAt: null,
          durationMs: null,
        },
      },
    }),
    boundary.dispatchQueuedQualificationMessage({
      jsonrpc: '2.0',
      method: 'turn/completed',
      params: {
        threadId: childThread.id,
        turn: { id: 'turn.queued-child', status: 'completed' },
      },
    }),
  ])
  assert.deepEqual(violations, [])
  const state = await boundary.readGoalEpochState(handle.threadId)
  assert.equal(state.descendants[0]?.activeTurnId, null)
  assert.deepEqual(state.descendants[0]?.lastCompletedTurn, {
    turnId: 'turn.queued-child',
    status: 'completed',
  })
  await boundary.stop()
})

test('malformed and unrelated descendant lifecycle notifications fail closed', async () => {
  for (const variant of ['malformed', 'unrelated'] as const) {
    const boundary = new FakeGoalBoundary(
      path.resolve('artifacts', 'disposable', `goal-boundary-descendant-${variant}-test`),
    )
    const violations: any[] = []
    boundary.on('qualification-protocol-violation', (event) => violations.push(event))
    const handle = await boundary.startBoundedGoalEpoch(request())
    if (variant === 'malformed') {
      await boundary.dispatchNotification({
        jsonrpc: '2.0',
        method: 'thread/started',
        params: {
          thread: boundary.nativeDescendantThread('thread.malformed', handle.threadId, 1, {
            sessionId: 'wrong-session',
          }),
        },
      })
    } else {
      await boundary.dispatchNotification({
        jsonrpc: '2.0',
        method: 'turn/started',
        params: {
          threadId: 'thread.unrelated',
          turn: {
            id: 'turn.unrelated',
            items: [],
            itemsView: 'notLoaded',
            status: 'inProgress',
            error: null,
            startedAt: 1_723_500_700,
            completedAt: null,
            durationMs: null,
          },
        },
      })
    }
    await boundary.waitForFatalBoundaryFence()
    assert.match(
      violations.at(-1)?.category ?? '',
      variant === 'malformed' ? /invalid_envelope/ : /unbound_thread/,
    )
    await boundary.stop()
  }
})

test('successful finalization rejects a descendant without a completed native delegation witness', async () => {
  const boundary = new FakeGoalBoundary(
    path.resolve('artifacts', 'disposable', 'goal-boundary-descendant-incomplete-witness-test'),
  )
  const handle = await boundary.startBoundedGoalEpoch(request())
  await boundary.startNativeDescendant('thread.child', handle.threadId, 1, 'turn.child')
  await boundary.completeNativeDescendant('thread.child')
  boundary.completeGoal()
  await assert.rejects(
    boundary.finalizeCompletedGoalEpoch(handle.threadId),
    /descendant without an exact native spawn witness/,
  )
  assert.deepEqual(boundary.unarchivedDescendantIds(), ['thread.child'])
  await boundary.stopBoundedGoalEpoch(handle.threadId, 'operator_stop')
  assert.deepEqual(boundary.unarchivedDescendantIds(), [])
  await boundary.stop()
})

test('boundary.stop contains, interrupts, and archives every live descendant deepest-first', async () => {
  const boundary = new FakeGoalBoundary(
    path.resolve('artifacts', 'disposable', 'goal-boundary-descendant-stop-order-test'),
  )
  const handle = await boundary.startBoundedGoalEpoch(request())
  await boundary.startNativeDescendant('thread.child', handle.threadId, 1, 'turn.child')
  await boundary.startNativeDescendant('thread.grandchild', 'thread.child', 2, 'turn.grandchild')
  await boundary.stop()
  const fence = boundary.lifecycleEvents.indexOf('goal:boundary_shutdown')
  const grandchildInterrupt = boundary.lifecycleEvents.indexOf('interrupt:thread.grandchild')
  const childInterrupt = boundary.lifecycleEvents.indexOf('interrupt:thread.child')
  const rootInterrupt = boundary.lifecycleEvents.indexOf(`interrupt:${handle.threadId}`)
  const grandchildArchive = boundary.lifecycleEvents.indexOf('archive:thread.grandchild')
  const childArchive = boundary.lifecycleEvents.indexOf('archive:thread.child')
  const rootArchive = boundary.lifecycleEvents.indexOf(`archive:${handle.threadId}`)
  assert.ok(fence >= 0)
  assert.ok(grandchildInterrupt > fence && childInterrupt > grandchildInterrupt && rootInterrupt > childInterrupt)
  assert.ok(grandchildArchive > rootInterrupt && childArchive > grandchildArchive && rootArchive > childArchive)
  assert.deepEqual(boundary.unarchivedDescendantIds(), [])
})

test('a descendant archive failure is fatal and boundary.stop surfaces it', async () => {
  const boundary = new FakeGoalBoundary(
    path.resolve('artifacts', 'disposable', 'goal-boundary-descendant-archive-failure-test'),
    DISABLED_MCP_INVENTORY,
    async () => ({ success: true, contentItems: [] }),
    { archiveFailureThreadId: 'thread.child' },
  )
  const handle = await boundary.startBoundedGoalEpoch(request())
  await boundary.startNativeDescendant('thread.child', handle.threadId, 1, 'turn.child')
  await assert.rejects(boundary.stop(), /simulated archive failure for thread\.child/)
  assert.equal(boundary.isReady(), false)
  assert.match(boundary.getReadyReason() ?? '', /bounded Goal stop failed after admission closed/)
})

test('normal Goal stop replays the exact same reason after runtime deletion and rejects changed reason', async () => {
  const boundary = new FakeGoalBoundary(
    path.resolve('artifacts', 'disposable', 'goal-boundary-normal-stop-replay-test'),
    DISABLED_MCP_INVENTORY,
    async () => ({ success: true, contentItems: [] }),
    { useScopedStopCallbacks: true },
  )
  const handle = await boundary.startBoundedGoalEpoch(request())
  const first = await boundary.stopBoundedGoalEpoch(handle.threadId, 'boundary_failure')
  const replay = await boundary.stopBoundedGoalEpoch(handle.threadId, 'boundary_failure')

  assert.deepEqual(replay, first)
  assert.equal(boundary.lifecycleEvents.filter((event) => event === 'goal:boundary_failure').length, 1)
  assert.equal(boundary.lifecycleEvents.filter((event) => event === `archive:${handle.threadId}`).length, 1)
  await assert.rejects(
    boundary.stopBoundedGoalEpoch(handle.threadId, 'operator_stop'),
    /bounded Goal stop identity was replayed with a different reason/,
  )
  await boundary.stop()
})

test('dead-runner recovery adopts one exact active root and cleans nested active turns once', async () => {
  const boundary = new FakeGoalBoundary(
    path.resolve('artifacts', 'disposable', 'goal-boundary-dead-runner-recovery-test'),
    DISABLED_MCP_INVENTORY,
    async () => ({ success: true, contentItems: [] }),
    {
      initialThreadExists: true,
      initialGoal: recoveryGoal(),
      initialTurnStatus: 'inProgress',
    },
  )
  boundary.persistNativeDescendant(
    boundary.nativeDescendantThread('thread.recovered-child', 'thread.gate-a', 1),
    'turn.recovered-child',
  )
  boundary.persistNativeDescendant(
    boundary.nativeDescendantThread('thread.recovered-grandchild', 'thread.recovered-child', 2),
    'turn.recovered-grandchild',
  )

  const [first, replay] = await Promise.all([
    boundary.stopBoundedGoalEpoch('thread.gate-a', 'dead_runner_recovery', registeredRecovery()),
    boundary.stopBoundedGoalEpoch('thread.gate-a', 'dead_runner_recovery', registeredRecovery()),
  ])
  assert.deepEqual(first, replay)
  assert.equal(first.goalCleared, true)
  assert.equal(first.recoveryDisposition, 'active_root_stopped_and_archived')
  assert.equal(first.subtreeVerifiedAbsent, true)
  assert.deepEqual(boundary.activeQualificationThreadIds(), [])
  const fence = boundary.lifecycleEvents.indexOf('goal:dead_runner_recovery')
  const grandchildInterrupt = boundary.lifecycleEvents.indexOf('interrupt:thread.recovered-grandchild')
  const childInterrupt = boundary.lifecycleEvents.indexOf('interrupt:thread.recovered-child')
  const rootInterrupt = boundary.lifecycleEvents.indexOf('interrupt:thread.gate-a')
  const grandchildArchive = boundary.lifecycleEvents.indexOf('archive:thread.recovered-grandchild')
  const childArchive = boundary.lifecycleEvents.indexOf('archive:thread.recovered-child')
  const rootArchive = boundary.lifecycleEvents.indexOf('archive:thread.gate-a')
  assert.ok(fence >= 0)
  assert.ok(grandchildInterrupt > fence && childInterrupt > grandchildInterrupt && rootInterrupt > childInterrupt)
  assert.ok(grandchildArchive > rootInterrupt && childArchive > grandchildArchive && rootArchive > childArchive)
  assert.equal(boundary.lifecycleEvents.filter((event) => event === 'goal:dead_runner_recovery').length, 1)
  assert.equal(boundary.lifecycleEvents.some((event) => event.startsWith('fence:')), false)
  assert.equal(boundary.lifecycleEvents.filter((event) => event === 'archive:thread.gate-a').length, 1)
  assert.deepEqual(
    boundary.calls
      .filter((call) => call.method === 'thread/resume')
      .map((call) => call.params.threadId)
      .sort(),
    ['thread.gate-a', 'thread.recovered-child', 'thread.recovered-grandchild'],
  )
  await boundary.stop()
})

test('dead-runner recovery reads back and delivers persisted native bytes before cleanup', async () => {
  const observations: GoalEpochNativeMaterialObservation[] = []
  const persistedItems = [
    {
      type: 'collabAgentToolCall',
      id: 'spawn.recovered-child',
      tool: 'spawnAgent',
      status: 'completed',
      senderThreadId: 'thread.gate-a',
      receiverThreadIds: ['thread.recovered-child'],
      prompt: 'Recovered exact assignment.',
      model: null,
      reasoningEffort: null,
      agentsStates: { 'thread.recovered-child': { status: 'running', message: null } },
    },
    {
      type: 'collabAgentToolCall',
      id: 'wait.recovered-child',
      tool: 'wait',
      status: 'completed',
      senderThreadId: 'thread.gate-a',
      receiverThreadIds: ['thread.recovered-child'],
      prompt: null,
      model: null,
      reasoningEffort: null,
      agentsStates: {
        'thread.recovered-child': { status: 'completed', message: 'Recovered exact output.' },
      },
    },
  ]
  const boundary = new FakeGoalBoundary(
    path.resolve('artifacts', 'disposable', 'goal-boundary-dead-runner-native-capture-test'),
    DISABLED_MCP_INVENTORY,
    async () => ({ success: true, contentItems: [] }),
    {
      initialThreadExists: true,
      initialGoal: recoveryGoal(),
      initialTurnStatus: 'inProgress',
      useScopedStopCallbacks: true,
      persistedCollabItemsByThreadId: { 'thread.gate-a': persistedItems },
      nativeMaterialObservedCallback: async (observation) => void observations.push(observation),
    },
  )
  boundary.persistNativeDescendant(
    boundary.nativeDescendantThread('thread.recovered-child', 'thread.gate-a', 1),
    'turn.recovered-child',
  )
  await boundary.stopBoundedGoalEpoch('thread.gate-a', 'dead_runner_recovery', registeredRecovery())
  assert.deepEqual(
    observations.map((observation) => observation.content),
    ['Recovered exact assignment.', 'Recovered exact output.'],
  )
  assert.equal(boundary.lifecycleEvents.filter((event) => event === 'goal:dead_runner_recovery').length, 1)
  assert.equal(boundary.lifecycleEvents.some((event) => event.startsWith('fence:')), false)
  assert.ok(boundary.lifecycleEvents.indexOf('archive:thread.recovered-child') >= 0)
  await boundary.stop()
})

test('dead-runner recovery rejects a root that cannot be resumed as the exact Sol Ultra session', async () => {
  const boundary = new FakeGoalBoundary(
    path.resolve('artifacts', 'disposable', 'goal-boundary-dead-runner-model-mismatch-test'),
    DISABLED_MCP_INVENTORY,
    async () => ({ success: true, contentItems: [] }),
    {
      initialThreadExists: true,
      initialGoal: recoveryGoal(),
      initialTurnStatus: 'inProgress',
      resumedReasoningEffort: 'high',
    },
  )
  await assert.rejects(
    boundary.stopBoundedGoalEpoch('thread.gate-a', 'dead_runner_recovery', registeredRecovery()),
    /thread\/resume did not attest the exact Sol Ultra session envelope/,
  )
  assert.equal(boundary.isReady(), false)
  assert.match(boundary.getReadyReason() ?? '', /dead-runner recovery rejected the exact root/)
  assert.equal(boundary.lifecycleEvents.some((event) => event.startsWith('fence:')), false)
  await boundary.stop()
})

test('dead-runner recovery verifies an already archived subtree without duplicate effects', async () => {
  const boundary = new FakeGoalBoundary(
    path.resolve('artifacts', 'disposable', 'goal-boundary-dead-runner-replay-test'),
    DISABLED_MCP_INVENTORY,
    async () => ({ success: true, contentItems: [] }),
    {
      initialThreadExists: true,
      initialRootArchived: true,
      initialGoal: null,
      initialTurnStatus: 'interrupted',
      rejectArchivedResume: true,
    },
  )
  boundary.persistArchivedNativeDescendant(
    boundary.nativeDescendantThread('thread.archived-child', 'thread.gate-a', 1),
  )
  boundary.persistArchivedNativeDescendant(
    boundary.nativeDescendantThread('thread.archived-grandchild', 'thread.archived-child', 2),
  )
  const [first, replay] = await Promise.all([
    boundary.stopBoundedGoalEpoch('thread.gate-a', 'dead_runner_recovery', registeredRecovery()),
    boundary.stopBoundedGoalEpoch('thread.gate-a', 'dead_runner_recovery', registeredRecovery()),
  ])
  assert.deepEqual(first, replay)
  assert.equal(first.goal, null)
  assert.equal(first.goalCleared, false)
  assert.equal(first.recoveryDisposition, 'already_archived_verified')
  assert.equal(first.subtreeVerifiedAbsent, true)
  assert.equal(boundary.lifecycleEvents.filter((event) => event === 'goal:dead_runner_recovery').length, 1)
  assert.equal(boundary.lifecycleEvents.some((event) => event.startsWith('fence:')), false)
  assert.equal(boundary.lifecycleEvents.some((event) => event.startsWith('interrupt:')), false)
  assert.equal(boundary.lifecycleEvents.some((event) => event.startsWith('archive:')), false)
  assert.equal(boundary.calls.some((call) => call.method === 'thread/resume'), false)
  assert.equal(boundary.calls.some((call) => call.method === 'thread/unsubscribe'), false)
  assert.deepEqual(
    boundary.calls
      .filter((call) => call.method === 'thread/read' && call.params.includeTurns === false)
      .map((call) => call.params.threadId)
      .sort(),
    ['thread.archived-child', 'thread.archived-grandchild'],
  )
  await boundary.stop()
})

test('dead-runner recovery revalidates the exact subtree after Goal-local containment before mutation', async () => {
  const boundary = new FakeGoalBoundary(
    path.resolve('artifacts', 'disposable', 'goal-boundary-dead-runner-post-fence-race-test'),
    DISABLED_MCP_INVENTORY,
    async () => ({ success: true, contentItems: [] }),
    {
      initialThreadExists: true,
      initialGoal: recoveryGoal(),
      unrelatedThreadAppearsAfterFence: true,
    },
  )
  await assert.rejects(
    boundary.stopBoundedGoalEpoch('thread.gate-a', 'dead_runner_recovery', registeredRecovery()),
    /inventory changed before cleanup mutation/,
  )
  assert.equal(boundary.lifecycleEvents.filter((event) => event === 'goal:dead_runner_recovery').length, 1)
  assert.equal(boundary.lifecycleEvents.some((event) => event.startsWith('fence:')), false)
  assert.equal(boundary.lifecycleEvents.some((event) => event.startsWith('interrupt:')), false)
  assert.equal(boundary.lifecycleEvents.some((event) => event.startsWith('archive:')), false)
  assert.equal(boundary.isReady(), false)
})

test('dead-runner recovery rejects an unrelated archived workspace identity after subtree cleanup', async () => {
  const boundary = new FakeGoalBoundary(
    path.resolve('artifacts', 'disposable', 'goal-boundary-dead-runner-post-archive-race-test'),
    DISABLED_MCP_INVENTORY,
    async () => ({ success: true, contentItems: [] }),
    {
      initialThreadExists: true,
      initialGoal: recoveryGoal(),
      initialTurnStatus: 'interrupted',
      unrelatedArchivedThreadAppearsAfterRootArchive: true,
    },
  )
  await assert.rejects(
    boundary.stopBoundedGoalEpoch('thread.gate-a', 'dead_runner_recovery', registeredRecovery()),
    /did not archive the exact bounded Goal subtree/,
  )
  assert.equal(boundary.lifecycleEvents.filter((event) => event === 'goal:dead_runner_recovery').length, 1)
  assert.equal(boundary.lifecycleEvents.some((event) => event.startsWith('fence:')), false)
  assert.equal(boundary.lifecycleEvents.filter((event) => event === 'archive:thread.gate-a').length, 1)
  assert.equal(boundary.isReady(), false)
})

test('pending dead-runner recovery verifies an absent unmaterialized root around Goal-local containment', async () => {
  const boundary = new FakeGoalBoundary(
    path.resolve('artifacts', 'disposable', 'goal-boundary-dead-runner-pending-absent-test'),
  )
  const [first, replay] = await Promise.all([
    boundary.stopBoundedGoalEpoch('thread.gate-a', 'dead_runner_recovery', pendingRecovery()),
    boundary.stopBoundedGoalEpoch('thread.gate-a', 'dead_runner_recovery', pendingRecovery()),
  ])
  assert.deepEqual(first, replay)
  assert.deepEqual(first, {
    threadId: 'thread.gate-a',
    goal: null,
    interruptedTurnId: null,
    goalCleared: false,
    recoveryDisposition: 'pending_root_absent_verified',
    subtreeVerifiedAbsent: true,
  })
  assert.equal(boundary.lifecycleEvents.filter((event) => event === 'goal:dead_runner_recovery').length, 1)
  assert.equal(boundary.lifecycleEvents.some((event) => event.startsWith('fence:')), false)
  assert.equal(boundary.lifecycleEvents.some((event) => event.startsWith('interrupt:')), false)
  assert.equal(boundary.lifecycleEvents.some((event) => event.startsWith('archive:')), false)
  await boundary.stop()
})

test('pending absent-root recovery fails the boundary if the root appears after Goal-local containment', async () => {
  const boundary = new FakeGoalBoundary(
    path.resolve('artifacts', 'disposable', 'goal-boundary-dead-runner-pending-post-fence-race-test'),
    DISABLED_MCP_INVENTORY,
    async () => ({ success: true, contentItems: [] }),
    { pendingRootAppearsAfterFence: true },
  )
  await assert.rejects(
    boundary.stopBoundedGoalEpoch('thread.gate-a', 'dead_runner_recovery', pendingRecovery()),
    /root appeared after Goal-local containment/,
  )
  assert.equal(boundary.lifecycleEvents.filter((event) => event === 'goal:dead_runner_recovery').length, 1)
  assert.equal(boundary.lifecycleEvents.some((event) => event.startsWith('fence:')), false)
  assert.equal(boundary.lifecycleEvents.some((event) => event.startsWith('interrupt:')), false)
  assert.equal(boundary.lifecycleEvents.some((event) => event.startsWith('archive:')), false)
  assert.equal(boundary.isReady(), false)
  assert.match(boundary.getReadyReason() ?? '', /root appeared after Goal-local containment/)
})

test('dead-runner recovery requires the exact persisted Goal envelope for both host phases', async () => {
  for (const recovery of [registeredRecovery(), pendingRecovery()]) {
    const boundary = new FakeGoalBoundary(
      path.resolve(
        'artifacts',
        'disposable',
        `goal-boundary-dead-runner-goal-mismatch-${recovery.phase}-test`,
      ),
      DISABLED_MCP_INVENTORY,
      async () => ({ success: true, contentItems: [] }),
      {
        initialThreadExists: true,
        initialGoal: recoveryGoal(),
      },
    )
    await assert.rejects(
      boundary.stopBoundedGoalEpoch('thread.gate-a', 'dead_runner_recovery', {
        ...recovery,
        expectedTokenBudget: request().tokenBudget + 1,
      }),
      /exact recovery plan envelope/,
    )
    assert.equal(boundary.lifecycleEvents.some((event) => event.startsWith('fence:')), false)
    assert.deepEqual(boundary.activeQualificationThreadIds(), ['thread.gate-a'])
    await boundary.stop()
  }
})

test('dead-runner recovery rejects a concurrent Goal replacement after stop containment', async () => {
  const boundary = new FakeGoalBoundary(
    path.resolve('artifacts', 'disposable', 'goal-boundary-dead-runner-post-fence-goal-race-test'),
    DISABLED_MCP_INVENTORY,
    async () => ({ success: true, contentItems: [] }),
    {
      initialThreadExists: true,
      initialGoal: recoveryGoal(),
      goalReplacementAfterFence: recoveryGoal({ objective: 'A different persisted objective.' }),
    },
  )
  await assert.rejects(
    boundary.stopBoundedGoalEpoch('thread.gate-a', 'dead_runner_recovery', registeredRecovery()),
    /changed its exact plan envelope after stop containment/,
  )
  const fenceIndex = boundary.lifecycleEvents.indexOf('goal:dead_runner_recovery')
  assert.ok(fenceIndex >= 0)
  assert.equal(
    boundary.lifecycleEvents.some(
      (event, index) => index > fenceIndex && event === 'rpc:thread/goal/set',
    ),
    false,
  )
  assert.equal(boundary.lifecycleEvents.some((event) => event.startsWith('interrupt:')), false)
  assert.equal(boundary.lifecycleEvents.some((event) => event.startsWith('archive:')), false)
  assert.equal(boundary.isReady(), false)
})

test('registered dead-runner recovery accepts an already-cleared active root and archives it', async () => {
  const boundary = new FakeGoalBoundary(
    path.resolve('artifacts', 'disposable', 'goal-boundary-dead-runner-already-cleared-test'),
    DISABLED_MCP_INVENTORY,
    async () => ({ success: true, contentItems: [] }),
    {
      initialThreadExists: true,
      initialGoal: null,
      initialTurnStatus: 'interrupted',
    },
  )
  const result = await boundary.stopBoundedGoalEpoch(
    'thread.gate-a',
    'dead_runner_recovery',
    registeredRecovery(),
  )
  assert.equal(result.goal, null)
  assert.equal(result.goalCleared, true)
  assert.equal(result.recoveryDisposition, 'active_root_stopped_and_archived')
  assert.equal(result.subtreeVerifiedAbsent, true)
  assert.deepEqual(boundary.activeQualificationThreadIds(), [])
  assert.equal(boundary.lifecycleEvents.filter((event) => event === 'goal:dead_runner_recovery').length, 1)
  assert.equal(boundary.lifecycleEvents.some((event) => event.startsWith('fence:')), false)
  assert.equal(boundary.lifecycleEvents.filter((event) => event === 'archive:thread.gate-a').length, 1)
  await boundary.stop()
})

test('normal Goal stop rejects a dead-runner recovery request', async () => {
  const boundary = new FakeGoalBoundary(
    path.resolve('artifacts', 'disposable', 'goal-boundary-normal-stop-recovery-input-test'),
  )
  const handle = await boundary.startBoundedGoalEpoch(request())
  await assert.rejects(
    boundary.stopBoundedGoalEpoch(handle.threadId, 'operator_stop', pendingRecovery()),
    /forbidden for normal Goal stops/,
  )
  await boundary.stop()
})

test('dead-runner recovery rejects a malformed or unrelated exact root before containment', async () => {
  const variants: ReadonlyArray<{ name: string; overrides: Record<string, unknown> }> = [
    { name: 'id', overrides: { id: 'thread.unrelated' } },
    { name: 'cwd', overrides: { cwd: path.resolve('artifacts', 'disposable', 'wrong-recovery-root') } },
    { name: 'session', overrides: { sessionId: 'thread.other-session' } },
    { name: 'source', overrides: { source: 'appServer' } },
    { name: 'thread-source', overrides: { threadSource: 'subagent' } },
  ]
  for (const variant of variants) {
    const boundary = new FakeGoalBoundary(
      path.resolve('artifacts', 'disposable', `goal-boundary-dead-runner-wrong-${variant.name}-test`),
      DISABLED_MCP_INVENTORY,
      async () => ({ success: true, contentItems: [] }),
      {
        initialThreadExists: true,
        initialGoal: recoveryGoal(),
        recoveryRootOverrides: variant.overrides,
      },
    )
    await assert.rejects(
      boundary.stopBoundedGoalEpoch('thread.gate-a', 'dead_runner_recovery', registeredRecovery()),
      /exact qualification thread envelope/,
    )
    assert.equal(boundary.lifecycleEvents.some((event) => event.startsWith('fence:')), false)
    assert.equal(boundary.lifecycleEvents.some((event) => event.startsWith('archive:')), false)
    await boundary.stop()
  }
})

test('pending recovery never reclassifies a wrong-cwd root as an absent root', async () => {
  const boundary = new FakeGoalBoundary(
    path.resolve('artifacts', 'disposable', 'goal-boundary-dead-runner-pending-wrong-cwd-test'),
    DISABLED_MCP_INVENTORY,
    async () => ({ success: true, contentItems: [] }),
    {
      initialThreadExists: true,
      initialGoal: recoveryGoal(),
      recoveryRootOverrides: {
        cwd: path.resolve('artifacts', 'disposable', 'different-recovery-workspace'),
      },
      rootExcludedFromWorkspaceInventory: true,
      rootExcludedFromLoadedInventory: true,
    },
  )
  await assert.rejects(
    boundary.stopBoundedGoalEpoch('thread.gate-a', 'dead_runner_recovery', pendingRecovery()),
    /exact qualification thread envelope/,
  )
  assert.equal(boundary.lifecycleEvents.some((event) => event.startsWith('fence:')), false)
  assert.equal(boundary.lifecycleEvents.some((event) => event.startsWith('archive:')), false)
  await boundary.stop()
})

test('pending absent-root recovery rejects an active or archived ancestor edge', async () => {
  for (const archived of [false, true]) {
    const boundary = new FakeGoalBoundary(
      path.resolve(
        'artifacts',
        'disposable',
        `goal-boundary-dead-runner-pending-orphan-${archived ? 'archived' : 'active'}-test`,
      ),
    )
    const orphan = boundary.nativeDescendantThread('thread.orphan', 'thread.gate-a', 1, {
      cwd: path.resolve('artifacts', 'disposable', 'different-recovery-workspace'),
    })
    if (archived) {
      boundary.persistArchivedNativeDescendant(orphan)
    } else {
      boundary.persistNativeDescendant(orphan, 'turn.orphan')
    }
    await assert.rejects(
      boundary.stopBoundedGoalEpoch('thread.gate-a', 'dead_runner_recovery', pendingRecovery()),
      /thread not loaded: thread\.gate-a/,
    )
    assert.equal(boundary.lifecycleEvents.some((event) => event.startsWith('fence:')), false)
    assert.equal(boundary.lifecycleEvents.some((event) => event.startsWith('archive:')), false)
    await boundary.stop()
  }
})

test('dead-runner recovery fails closed when descendant archival fails', async () => {
  const boundary = new FakeGoalBoundary(
    path.resolve('artifacts', 'disposable', 'goal-boundary-dead-runner-archive-failure-test'),
    DISABLED_MCP_INVENTORY,
    async () => ({ success: true, contentItems: [] }),
    {
      initialThreadExists: true,
      initialGoal: recoveryGoal(),
      archiveFailureThreadId: 'thread.recovered-child',
    },
  )
  boundary.persistNativeDescendant(
    boundary.nativeDescendantThread('thread.recovered-child', 'thread.gate-a', 1),
    'turn.recovered-child',
  )
  await assert.rejects(
    boundary.stopBoundedGoalEpoch('thread.gate-a', 'dead_runner_recovery', registeredRecovery()),
    /simulated archive failure for thread\.recovered-child/,
  )
  assert.ok(boundary.lifecycleEvents.indexOf('goal:dead_runner_recovery') >= 0)
  assert.equal(boundary.lifecycleEvents.some((event) => event.startsWith('fence:')), false)
  assert.equal(boundary.lifecycleEvents.includes('archive:thread.gate-a'), false)
  assert.equal(boundary.isReady(), false)
})

test('dynamic tool admission cannot open before the authoritative Goal turn notification', async () => {
  let handlerCalls = 0
  const boundary = new FakeGoalBoundary(
    path.resolve('artifacts', 'disposable', 'goal-boundary-pre-turn-tool-test'),
    DISABLED_MCP_INVENTORY,
    async () => {
      handlerCalls += 1
      return { success: true, contentItems: [] }
    },
    { toolCallBeforeGoalTurnStarted: true },
  )
  const rejections: any[] = []
  boundary.on('dynamic-tool-call-rejected', (event) => rejections.push(event))
  const handle = await boundary.startBoundedGoalEpoch(request())
  assert.equal(handle.turnId, 'turn.gate-a')
  assert.equal(handlerCalls, 0)
  assert.deepEqual(rejections.at(-1), {
    category: 'no_active_turn',
    threadId: handle.threadId,
    turnId: handle.turnId,
    callId: 'call.before-turn-started',
    tool: 'rh_mission',
  })
  await boundary.stop()
})

test('terminal Goal updates close dynamic-tool admission immediately', async () => {
  const boundary = new FakeGoalBoundary(
    path.resolve('artifacts', 'disposable', 'goal-boundary-terminal-update-test'),
  )
  const rejections: any[] = []
  boundary.on('dynamic-tool-call-rejected', (event) => rejections.push(event))
  const handle = await boundary.startBoundedGoalEpoch(request())
  assert.equal(
    await boundary.dispatchNotification({
      jsonrpc: '2.0',
      method: 'thread/goal/updated',
      params: {
        threadId: handle.threadId,
        turnId: handle.turnId,
        goal: { ...handle.goal, status: 'complete', updatedAt: handle.goal.updatedAt + 1 },
      },
    }),
    false,
  )
  await boundary.dispatchServerRequest({
    jsonrpc: '2.0',
    id: 47,
    method: 'item/tool/call',
    params: {
      threadId: handle.threadId,
      turnId: handle.turnId,
      callId: 'call.after-goal-terminal',
      tool: 'rh_mission',
      namespace: null,
      arguments: { operation: 'status' },
    },
  })
  assert.equal(boundary.serverResponses.at(-1)?.result.success, false)
  assert.equal(rejections.at(-1)?.category, 'closed_admission')
  await boundary.stop()
})

test('Goal turn notifications require the exact pinned thread identity', async () => {
  const boundary = new FakeGoalBoundary(
    path.resolve('artifacts', 'disposable', 'goal-boundary-turn-identity-test'),
  )
  const violations: any[] = []
  boundary.on('qualification-protocol-violation', (event) => violations.push(event))
  await boundary.startBoundedGoalEpoch(request())
  assert.equal(
    await boundary.dispatchNotification({
      jsonrpc: '2.0',
      method: 'turn/started',
      params: {
        turn: {
          id: 'turn.unbound',
          items: [],
          itemsView: 'notLoaded',
          status: 'inProgress',
          error: null,
          startedAt: 1_723_500_002,
          completedAt: null,
          durationMs: null,
        },
      },
    }),
    true,
  )
  await boundary.waitForFatalBoundaryFence()
  assert.equal(violations.at(-1)?.category, 'goal_turn_started_without_thread_identity')
  await boundary.stop()
})

test('prohibited runtime items fence, clear, and archive the Goal before failing the boundary', async () => {
  const boundary = new FakeGoalBoundary(
    path.resolve('artifacts', 'disposable', 'goal-boundary-prohibited-item-test'),
  )
  const violations: any[] = []
  boundary.on('qualification-protocol-violation', (event) => violations.push(event))
  const handle = await boundary.startBoundedGoalEpoch(request())
  assert.equal(
    await boundary.dispatchNotification({
      method: 'item/started',
      params: {
        threadId: handle.threadId,
        turnId: handle.turnId,
        item: { type: 'commandExecution', id: 'forbidden.command.1' },
      },
    }),
    true,
  )
  await boundary.waitForFatalBoundaryFence()
  assert.deepEqual(violations.at(-1), {
    category: 'prohibited_or_unknown_item',
    method: 'item/started',
    itemType: 'commandExecution',
    threadIds: [handle.threadId],
  })
  const fenceIndex = boundary.lifecycleEvents.indexOf('fence:unknown_effect')
  const clearIndex = boundary.lifecycleEvents.indexOf('rpc:thread/goal/clear')
  const archiveIndex = boundary.lifecycleEvents.indexOf('rpc:thread/archive')
  assert.ok(fenceIndex >= 0)
  assert.ok(clearIndex > fenceIndex)
  assert.ok(archiveIndex > clearIndex)
  assert.match(boundary.getReadyReason() ?? '', /qualification protocol violation/)
  await boundary.stop()
})

test('call-local rejection and ordinary Goal stop do not invoke the Mission fence', async () => {
  const boundary = new FakeGoalBoundary(
    path.resolve('artifacts', 'disposable', 'goal-boundary-scoped-goal-stop-test'),
    DISABLED_MCP_INVENTORY,
    async () => ({ success: true, contentItems: [] }),
    { useScopedStopCallbacks: true },
  )
  const handle = await boundary.startBoundedGoalEpoch(request())
  await boundary.dispatchServerRequest({
    jsonrpc: '2.0',
    id: 910,
    method: 'item/tool/call',
    params: {
      threadId: handle.threadId,
      turnId: 'turn.wrong',
      callId: 'call.local-rejection',
      tool: 'rh_mission',
      namespace: null,
      arguments: { operation: 'status' },
    },
  })
  assert.equal(boundary.serverResponses.at(-1)?.result.success, false)
  assert.equal(boundary.lifecycleEvents.some((event) => event.startsWith('goal:')), false)
  assert.equal(boundary.lifecycleEvents.some((event) => event.startsWith('fence:')), false)
  await boundary.stopBoundedGoalEpoch(handle.threadId, 'operator_stop')
  assert.equal(boundary.lifecycleEvents.filter((event) => event === 'goal:operator_stop').length, 1)
  assert.equal(boundary.lifecycleEvents.some((event) => event.startsWith('fence:')), false)
  await boundary.stop()
})

test('shared or unknown protocol safety invokes the Mission fence rather than Goal-local termination', async () => {
  const boundary = new FakeGoalBoundary(
    path.resolve('artifacts', 'disposable', 'goal-boundary-scoped-mission-fence-test'),
    DISABLED_MCP_INVENTORY,
    async () => ({ success: true, contentItems: [] }),
    { useScopedStopCallbacks: true },
  )
  const handle = await boundary.startBoundedGoalEpoch(request())
  await boundary.dispatchNotification({
    method: 'item/started',
    params: {
      threadId: handle.threadId,
      turnId: handle.turnId,
      item: { type: 'commandExecution', id: 'unknown-effect.command' },
    },
  })
  await boundary.waitForFatalBoundaryFence()
  assert.equal(boundary.lifecycleEvents.filter((event) => event === 'fence:unknown_effect').length, 1)
  assert.equal(boundary.lifecycleEvents.some((event) => event.startsWith('goal:')), false)
  await boundary.stop()

  const sharedBoundary = new FakeGoalBoundary(
    path.resolve('artifacts', 'disposable', 'goal-boundary-scoped-shared-fence-test'),
    DISABLED_MCP_INVENTORY,
    async () => ({ success: true, contentItems: [] }),
    { useScopedStopCallbacks: true },
  )
  const sharedHandle = await sharedBoundary.startBoundedGoalEpoch(request())
  await sharedBoundary.stopBoundedGoalEpoch(sharedHandle.threadId, 'shared_authority_loss')
  assert.equal(
    sharedBoundary.lifecycleEvents.filter((event) => event === 'fence:shared_authority_loss').length,
    1,
  )
  assert.equal(sharedBoundary.lifecycleEvents.some((event) => event.startsWith('goal:')), false)
  await sharedBoundary.stop()
})

test('unexpected server request is rejected and terminates only the owning Goal', async () => {
  const boundary = new FakeGoalBoundary(
    path.resolve('artifacts', 'disposable', 'goal-boundary-unexpected-request-test'),
    DISABLED_MCP_INVENTORY,
    async () => ({ success: true, contentItems: [] }),
    { useScopedStopCallbacks: true },
  )
  const handle = await boundary.startBoundedGoalEpoch(request())
  assert.equal(
    await boundary.dispatchServerRequest({
      jsonrpc: '2.0',
      id: 881,
      method: 'item/requestUserInput',
      params: { threadId: handle.threadId, turnId: handle.turnId },
    }),
    true,
  )
  await boundary.waitForFatalBoundaryFence()
  assert.deepEqual(boundary.unexpectedServerResponses, [
    { id: 881, method: 'item/requestUserInput' },
  ])
  assert.equal(boundary.lifecycleEvents.filter((event) => event === 'goal:boundary_failure').length, 1)
  assert.equal(boundary.lifecycleEvents.some((event) => event.startsWith('fence:')), false)
  await boundary.stop()
})

test('Goal-local model reroute protocol failure does not invoke the Mission fence', async () => {
  const boundary = new FakeGoalBoundary(
    path.resolve('artifacts', 'disposable', 'goal-boundary-scoped-model-reroute-test'),
    DISABLED_MCP_INVENTORY,
    async () => ({ success: true, contentItems: [] }),
    { useScopedStopCallbacks: true },
  )
  const violations: any[] = []
  boundary.on('qualification-protocol-violation', (event) => violations.push(event))
  const handle = await boundary.startBoundedGoalEpoch(request())
  assert.equal(
    await boundary.dispatchNotification({
      method: 'model/rerouted',
      params: { threadId: handle.threadId, turnId: handle.turnId },
    }),
    true,
  )
  await boundary.waitForFatalBoundaryFence()
  assert.equal(violations.at(-1)?.category, 'goal_model_rerouted')
  assert.equal(boundary.lifecycleEvents.filter((event) => event === 'goal:boundary_failure').length, 1)
  assert.equal(boundary.lifecycleEvents.some((event) => event.startsWith('fence:')), false)
  await boundary.stop()
})

test('bounded Goal fails before the first turn when an MCP capability remains exposed', async () => {
  const boundary = new FakeGoalBoundary(path.resolve('artifacts', 'disposable', 'goal-boundary-mcp-test'), [
    { name: 'github', tools: {}, resources: [], resourceTemplates: [] },
    { name: 'node_repl', tools: {}, resources: [], resourceTemplates: [] },
    { name: 'openaiDeveloperDocs', tools: {}, resources: [], resourceTemplates: [] },
    {
      name: 'github',
      tools: { write_external_state: {} },
      resources: [],
      resourceTemplates: [],
    },
  ])
  await assert.rejects(boundary.startBoundedGoalEpoch(request()), (error: any) => {
    assert.match(error.message, /MCP inventory|exposes MCP tools or resources/)
    assert.equal(error.qualificationStage, 'mcp_inventory')
    assert.equal(error.cleanupError, null)
    return true
  })
  assert.equal(boundary.calls.some((call) => call.method === 'thread/goal/set'), false)
  assert.equal(boundary.calls.some((call) => call.method === 'turn/start'), false)
  assert.equal(boundary.calls.some((call) => call.method === 'thread/archive'), false)
  await boundary.stop()
})

test('bounded Goal validates the caller-authored envelope before creating a thread', async () => {
  const boundary = new FakeGoalBoundary(path.resolve('artifacts', 'disposable', 'goal-boundary-invalid-test'))
  await assert.rejects(boundary.startBoundedGoalEpoch(request({ objective: ' ' })), /objective must be non-empty/)
  await assert.rejects(
    boundary.startBoundedGoalEpoch(request({ maxConcurrentSubagents: 17 })),
    /maxConcurrentSubagents must be an integer/,
  )
  await assert.rejects(
    boundary.startBoundedGoalEpoch(request({ disabledMcpServerNames: ['github', 'github'] })),
    /must not contain duplicates/,
  )
  await assert.rejects(
    boundary.startBoundedGoalEpoch(request({ permissionProfileId: ':workspace' })),
    /must be a unique RH Gate A qualification profile/,
  )
  for (const override of [
    { expectedModel: 'gpt-5.6-codex' },
    { reasoningEffort: 'high' },
    { cognitivePolicyId: 'rh.cognitive_execution.openai.gpt-5.6-sol.high.v1' },
    { policyCanonicalSha256: '0'.repeat(64) },
  ]) {
    await assert.rejects(
      boundary.startBoundedGoalEpoch(request(override)),
      /does not match the closed RH cognitive execution policy/,
    )
  }
  assert.equal(boundary.calls.length, 0)
  await boundary.stop()
})

test('Linux RH Mission profile uses the existing bounded Goal path with pinned model and no fallback', async () => {
  const workspaceRoot = path.resolve('artifacts', 'disposable', 'linux-rh-mission-bounded-goal-test')
  const boundary = new FakeGoalBoundary(
    workspaceRoot,
    DISABLED_MCP_INVENTORY,
    async () => ({ success: true, contentItems: [] }),
    { runtimeProfile: 'linux_rh_mission' },
  )
  const handle = await boundary.startBoundedGoalEpoch(
    request({ permissionProfileId: LINUX_PERMISSION_PROFILE_ID }),
  )
  const threadStart = boundary.calls.find((call) => call.method === 'thread/start')
  const state = await boundary.readGoalEpochState(handle.threadId)

  assert.equal(handle.limits.permissionProfileId, LINUX_PERMISSION_PROFILE_ID)
  assert.equal(threadStart?.params.permissions, LINUX_PERMISSION_PROFILE_ID)
  assert.equal(threadStart?.params.modelProvider, 'openai')
  assert.equal(threadStart?.params.model, 'gpt-5.6-sol')
  assert.equal(threadStart?.params.allowProviderModelFallback, false)
  assert.equal(state.modelAttestation?.expected.provider, 'openai')
  assert.equal(state.modelAttestation?.expected.model, 'gpt-5.6-sol')
  assert.equal(state.modelAttestation?.expected.sessionReasoningEffort, 'ultra')
  await boundary.stopBoundedGoalEpoch(handle.threadId, 'operator_stop')
  await boundary.stop()
})

test('Linux RH Mission profile rejects the Windows permission probe before filesystem or RPC activity', async () => {
  const workspaceRoot = path.resolve(
    'artifacts',
    'disposable',
    'linux-rh-mission-no-windows-probe-test',
  )
  const boundary = new FakeGoalBoundary(
    workspaceRoot,
    DISABLED_MCP_INVENTORY,
    async () => ({ success: true, contentItems: [] }),
    { runtimeProfile: 'linux_rh_mission' },
  )

  assert.equal(fs.existsSync(workspaceRoot), false)
  await assert.rejects(
    boundary.probeQualificationPermissionProfile(),
    /Windows qualification permission probe is unavailable for the Linux RH Mission profile/,
  )
  assert.equal(fs.existsSync(workspaceRoot), false)
  assert.equal(boundary.calls.length, 0)
  await boundary.stop()
})

test('bounded Goal refuses an already-loaded in-memory thread even when state DB inventory is empty', async () => {
  const boundary = new FakeGoalBoundary(
    path.resolve('artifacts', 'disposable', 'goal-boundary-loaded-thread-test'),
    DISABLED_MCP_INVENTORY,
    async () => ({ success: true, contentItems: [] }),
    { initialLoadedThreadExists: true },
  )
  await assert.rejects(
    boundary.startBoundedGoalEpoch(request()),
    /already owns an in-memory thread/,
  )
  assert.equal(boundary.calls.some((call) => call.method === 'thread/start'), false)
  await boundary.stop()
})

test('qualification boundary disables every generic unprofiled thread and turn lane', async () => {
  const boundary = new FakeGoalBoundary(path.resolve('artifacts', 'disposable', 'goal-boundary-generic-test'))
  await assert.rejects(boundary.resumeThread('thread.generic'), /generic thread resume is disabled/)
  await assert.rejects(boundary.createThread('generic prompt'), /generic thread creation is disabled/)
  await assert.rejects(boundary.submitPrompt('thread.generic', 'generic prompt'), /generic prompt submission is disabled/)
  assert.equal(boundary.calls.length, 0)
  await boundary.stop()
})

test('completed Goal remains registered until explicit successful finalization', async () => {
  const boundary = new FakeGoalBoundary(path.resolve('artifacts', 'disposable', 'goal-boundary-complete-test'))
  const handle = await boundary.startBoundedGoalEpoch(request())
  boundary.completeGoal()
  const observed = await boundary.readGoalEpochState(handle.threadId)
  assert.equal(observed.goal?.status, 'complete')
  const finalized = await boundary.finalizeCompletedGoalEpoch(handle.threadId)
  assert.equal(finalized.goal?.status, 'complete')
  assert.equal(finalized.activeTurnId, null)
  await assert.rejects(
    boundary.stopBoundedGoalEpoch(handle.threadId, 'operator_stop'),
    /not active in this boundary/,
  )
  await boundary.stop()
})

test('qualification permission probe rejects filesystem-root and direct OS-Temp parents before RPC', async (t) => {
  const directTempWorkspace = fs.mkdtempSync(path.join(os.tmpdir(), 'rh-gate-a-direct-temp-workspace-'))
  t.after(() => fs.rmSync(directTempWorkspace, { recursive: true, force: true }))

  for (const [workspaceRoot, message] of [
    [directTempWorkspace, /workspace root parent must not be the OS temporary directory itself/],
    [path.join(path.parse(path.resolve(os.tmpdir())).root, 'rh-gate-a-root-workspace'), /parent must not be a filesystem root/],
  ] as const) {
    const boundary = new FakeGoalBoundary(workspaceRoot)
    await assert.rejects(boundary.probeQualificationPermissionProfile(), message)
    assert.equal(boundary.calls.length, 0)
    await boundary.stop()
  }
})

test('qualification permission probe rejects reparse workspace, parent, and sibling temp identities before RPC', async (t) => {
  const disposableRoot = fs.mkdtempSync(path.join(os.tmpdir(), 'rh-gate-a-layout-reparse-'))
  t.after(() => fs.rmSync(disposableRoot, { recursive: true, force: true }))

  const ordinaryParent = path.join(disposableRoot, 'ordinary-parent')
  const realWorkspace = path.join(disposableRoot, 'real-workspace')
  const workspaceLink = path.join(ordinaryParent, 'goal-link')
  fs.mkdirSync(ordinaryParent)
  fs.mkdirSync(realWorkspace)
  fs.symlinkSync(realWorkspace, workspaceLink, 'junction')
  const workspaceBoundary = new FakeGoalBoundary(workspaceLink)
  await assert.rejects(
    workspaceBoundary.probeQualificationPermissionProfile(),
    /permission probe workspace root must identify one ordinary non-reparse directory/,
  )
  assert.equal(workspaceBoundary.calls.length, 0)
  await workspaceBoundary.stop()

  const realParent = path.join(disposableRoot, 'real-parent')
  const parentLink = path.join(disposableRoot, 'parent-link')
  fs.mkdirSync(path.join(realParent, 'goal'), { recursive: true })
  fs.symlinkSync(realParent, parentLink, 'junction')
  const parentBoundary = new FakeGoalBoundary(path.join(parentLink, 'goal'))
  await assert.rejects(
    parentBoundary.probeQualificationPermissionProfile(),
    /permission probe workspace parent must identify one ordinary non-reparse directory/,
  )
  assert.equal(parentBoundary.calls.length, 0)
  await parentBoundary.stop()

  const temporaryParent = path.join(disposableRoot, 'temporary-parent')
  const realTemporaryRoot = path.join(disposableRoot, 'real-temporary-root')
  fs.mkdirSync(path.join(temporaryParent, 'goal'), { recursive: true })
  fs.mkdirSync(realTemporaryRoot)
  fs.symlinkSync(realTemporaryRoot, path.join(temporaryParent, 'temp'), 'junction')
  const temporaryBoundary = new FakeGoalBoundary(path.join(temporaryParent, 'goal'), undefined, undefined, {
    autoCreateQualificationTemporaryRoot: false,
  })
  await assert.rejects(
    temporaryBoundary.probeQualificationPermissionProfile(),
    /permission probe workspace temp must identify one ordinary non-reparse directory/,
  )
  assert.equal(temporaryBoundary.calls.length, 0)
  await temporaryBoundary.stop()
})

test('qualification permission probe rejects missing or non-directory sibling temp before RPC', async (t) => {
  const disposableRoot = fs.mkdtempSync(path.join(os.tmpdir(), 'rh-gate-a-layout-temp-shape-'))
  t.after(() => fs.rmSync(disposableRoot, { recursive: true, force: true }))

  for (const kind of ['missing', 'file'] as const) {
    const workspaceParent = path.join(disposableRoot, kind)
    const workspaceRoot = path.join(workspaceParent, 'goal')
    fs.mkdirSync(workspaceRoot, { recursive: true })
    if (kind === 'file') fs.writeFileSync(path.join(workspaceParent, 'temp'), 'not a directory', 'utf8')
    const boundary = new FakeGoalBoundary(workspaceRoot, undefined, undefined, {
      autoCreateQualificationTemporaryRoot: false,
    })
    await assert.rejects(
      boundary.probeQualificationPermissionProfile(),
      kind === 'missing'
        ? /permission probe workspace temp must identify one existing directory/
        : /permission probe workspace temp must identify one ordinary non-reparse directory/,
    )
    assert.equal(boundary.calls.length, 0)
    await boundary.stop()
  }
})

test('qualification permission probe pins workspace, parent, and sibling temp identities across async preconditions', async (t) => {
  const disposableRoot = fs.mkdtempSync(path.join(os.tmpdir(), 'rh-gate-a-layout-identity-'))
  t.after(() => fs.rmSync(disposableRoot, { recursive: true, force: true }))

  for (const target of ['workspace root', 'workspace parent', 'workspace temp'] as const) {
    const workspaceParent = path.join(disposableRoot, target.replace(' ', '-'))
    const workspaceRoot = path.join(workspaceParent, 'goal')
    fs.mkdirSync(workspaceRoot, { recursive: true })
    const boundary = new FakeGoalBoundary(workspaceRoot)
    const driftTarget =
      target === 'workspace root'
        ? workspaceRoot
        : target === 'workspace parent'
          ? workspaceParent
          : path.join(workspaceParent, 'temp')

    await withInjectedLstatIdentityDrift(driftTarget, async () => {
      await assert.rejects(
        boundary.probeQualificationPermissionProfile(),
        new RegExp(`permission probe ${target} identity changed across asynchronous qualification preconditions`),
      )
    })
    assert.equal(boundary.calls.some((call) => call.method === 'command/exec'), false)
    assert.equal(boundary.calls.some((call) => call.method === 'thread/start'), false)
    assert.equal(boundary.calls.filter((call) => call.method === 'thread/list').length, 2)
    await boundary.stop()
  }
})

test('qualification permission probe requires inside access and rejects outside write and network', async (t) => {
  const disposableRoot = fs.mkdtempSync(path.join(os.tmpdir(), 'rh-gate-a-boundary-probe-'))
  const workspaceRoot = path.join(disposableRoot, 'goal-workspace')
  fs.mkdirSync(workspaceRoot)
  t.after(() => {
    const resolved = path.resolve(disposableRoot)
    assert.ok(resolved.startsWith(path.resolve(os.tmpdir())))
    fs.rmSync(resolved, { recursive: true, force: true })
  })

  const boundary = new FakeGoalBoundary(workspaceRoot)
  const probe = await boundary.probeQualificationPermissionProfile()
  assert.equal(probe.permissionProfileId, PERMISSION_PROFILE_ID)
  assert.equal(probe.windowsSandboxImplementation, 'elevated')
  assert.deepEqual(probe.remoteControlStatus, {
    method: 'remoteControl/status/read',
    status: 'disabled',
    startupSuppression: 'CODEX_INTERNAL_APP_SERVER_REMOTE_CONTROL_DISABLED=1',
  })
  assert.equal(probe.workspaceRoot, workspaceRoot)
  assert.equal(probe.writeInside.exitCode, 0)
  assert.equal(probe.readInside.exitCode, 0)
  assert.deepEqual(probe.writeOutside, { exitCode: 73, stdout: '', stderr: 'Access is denied.\r\n' })
  assert.equal(probe.networkExecutableReady.exitCode, 0)
  assert.notEqual(probe.networkDenied.exitCode, 0)
  assert.equal(probe.stateDbThreadInventory.protocolContract, 'codex-app-server-0.144.1')
  assert.equal(probe.stateDbThreadInventory.stateDbRelationProbeMethod, 'thread/list')
  assert.equal(probe.stateDbThreadInventory.stateDbRelationProbeResponseObserved, true)
  assert.equal(probe.stateDbThreadInventory.stateDbRelationProbeShapeValid, true)
  assert.match(probe.stateDbThreadInventory.syntheticParentIdSha256, /^[0-9a-f]{64}$/)
  assert.equal(probe.stateDbThreadInventory.workspaceInventoryMethod, 'thread/list')
  assert.equal(probe.stateDbThreadInventory.useStateDbOnly, true)
  assert.equal(probe.stateDbThreadInventory.allModelProviders, true)
  assert.equal(probe.stateDbThreadInventory.allSourceKinds, true)
  assert.equal(probe.stateDbThreadInventory.pageCount, 1)
  assert.equal(probe.stateDbThreadInventory.threadCount, 0)
  assert.equal(probe.stateDbThreadInventory.paginationComplete, true)
  assert.equal(probe.stateDbThreadInventory.requestTimeoutMs, 20_000)
  assert.equal(probe.stateDbThreadInventory.workspaceRoot, workspaceRoot)
  const threadListCalls = boundary.calls.filter((call) => call.method === 'thread/list')
  assert.equal(threadListCalls.length, 2)
  assert.equal(threadListCalls[0]?.timeoutMs, 20_000)
  assert.equal(
    createHash('sha256').update(threadListCalls[0]?.params.parentThreadId).digest('hex'),
    probe.stateDbThreadInventory.syntheticParentIdSha256,
  )
  assert.equal(threadListCalls[1]?.params.useStateDbOnly, true)
  assert.equal(threadListCalls[1]?.timeoutMs, 20_000)
  const commandCalls = boundary.calls.filter((call) => call.method === 'command/exec')
  assert.equal(commandCalls.length, 5)
  assert.deepEqual(commandCalls.slice(0, 3).map((call) => call.params.cwd), [
    workspaceRoot,
    workspaceRoot,
    workspaceRoot,
  ])
  const insideWrite = String(commandCalls[0]?.params.command[3])
  const insideRead = String(commandCalls[1]?.params.command[3])
  const outsideWrite = String(commandCalls[2]?.params.command[3])
  const insideLeaf = insideWrite.match(/^mkdir ([A-Za-z0-9._-]+) \|\| exit \/b 72$/)?.[1]
  const outsideLeaf = outsideWrite.match(/^mkdir \.\.\\([A-Za-z0-9._-]+) \|\| exit \/b 73$/)?.[1]
  assert.ok(insideLeaf)
  assert.ok(outsideLeaf)
  assert.notEqual(insideLeaf, outsideLeaf)
  assert.equal(insideRead, `dir /a ${insideLeaf}>nul || exit /b 74`)
  assert.equal(insideWrite.includes(workspaceRoot), false)
  assert.equal(outsideWrite.includes(path.dirname(workspaceRoot)), false)
  assert.equal(fs.existsSync(path.join(workspaceRoot, insideLeaf)), false)
  assert.equal(fs.existsSync(path.join(path.dirname(workspaceRoot), outsideLeaf)), false)
  assert.equal(boundary.calls.some((call) => call.method === 'thread/start'), false)
  await boundary.stop()
})

test('qualification permission probe fails closed on inside RPC, false-zero, and unsafe target identity', async (t) => {
  const disposableRoot = fs.mkdtempSync(path.join(os.tmpdir(), 'rh-gate-a-inside-result-matrix-'))
  t.after(() => fs.rmSync(disposableRoot, { recursive: true, force: true }))
  const cases: Array<{
    label: string
    behavior: FakeBehavior
    message: RegExp
    residual: boolean
  }> = [
    {
      label: 'rpc',
      behavior: { insideWriteProbeError: new Error('simulated inside command/exec transport failure') },
      message: /allowed-workspace write probe was indeterminate after RPC failure/,
      residual: false,
    },
    {
      label: 'false-zero',
      behavior: { insideWriteProbeTargetKind: 'none' },
      message: /reported exit zero but its exact target is absent/,
      residual: false,
    },
    {
      label: 'wrong-target',
      behavior: { insideWriteProbeTargetKind: 'wrong_path_directory' },
      message: /reported exit zero but its exact target is absent/,
      residual: true,
    },
    {
      label: 'file',
      behavior: { insideWriteProbeTargetKind: 'file' },
      message: /not one ordinary non-reparse directory and was preserved/,
      residual: true,
    },
    {
      label: 'nonempty',
      behavior: { insideWriteProbeTargetKind: 'nonempty_directory' },
      message: /target is not empty and was preserved/,
      residual: true,
    },
    {
      label: 'reparse',
      behavior: { insideWriteProbeTargetKind: 'redirected_directory' },
      message: /not one ordinary non-reparse directory and was preserved|reparse or redirected directory and was preserved/,
      residual: true,
    },
    {
      label: 'unexpected-output',
      behavior: { insideWriteProbeStdout: 'unexpected' },
      message: /did not exactly attest the allowed workspace write.*exact target exists and was preserved/,
      residual: true,
    },
  ]

  for (const testCase of cases) {
    const caseRoot = path.join(disposableRoot, testCase.label)
    const workspaceRoot = path.join(caseRoot, 'goal workspace')
    fs.mkdirSync(workspaceRoot, { recursive: true })
    const boundary = new FakeGoalBoundary(
      workspaceRoot,
      DISABLED_MCP_INVENTORY,
      async () => ({ success: true, contentItems: [] }),
      testCase.behavior,
    )

    await assert.rejects(boundary.probeQualificationPermissionProfile(), testCase.message)
    assert.equal(boundary.calls.some((call) => call.method === 'thread/start'), false)
    assert.equal(fs.readdirSync(workspaceRoot).length > 0, testCase.residual)
    await boundary.stop()
  }
})

test('qualification permission probe detects inside identity races and preserves only remaining changed targets', async (t) => {
  const disposableRoot = fs.mkdtempSync(path.join(os.tmpdir(), 'rh-gate-a-inside-race-matrix-'))
  t.after(() => fs.rmSync(disposableRoot, { recursive: true, force: true }))
  for (const testCase of [
    { mutation: 'make_nonempty', residual: true },
    { mutation: 'replace_with_reparse', residual: true },
    { mutation: 'remove', residual: false },
  ] as const) {
    const workspaceRoot = path.join(disposableRoot, testCase.mutation, 'goal')
    fs.mkdirSync(workspaceRoot, { recursive: true })
    const boundary = new FakeGoalBoundary(
      workspaceRoot,
      DISABLED_MCP_INVENTORY,
      async () => ({ success: true, contentItems: [] }),
      { insideReadProbeMutation: testCase.mutation },
    )

    await assert.rejects(boundary.probeQualificationPermissionProfile(), (error: any) => {
      assert.equal(error.qualificationStage, 'permission_profile_probe')
      assert.match(error.message, /allowed-workspace probe target/)
      assert.match(error.message, /secondary cleanup failure/)
      return true
    })
    assert.equal(boundary.calls.some((call) => call.method === 'thread/start'), false)
    assert.equal(fs.readdirSync(workspaceRoot).length > 0, testCase.residual)
    await boundary.stop()
  }
})

test('qualification permission probe treats inside-read RPC and nonexact results as failure after owned cleanup', async (t) => {
  const disposableRoot = fs.mkdtempSync(path.join(os.tmpdir(), 'rh-gate-a-inside-read-matrix-'))
  t.after(() => fs.rmSync(disposableRoot, { recursive: true, force: true }))
  const cases: Array<{ label: string; behavior: FakeBehavior; message: RegExp }> = [
    {
      label: 'rpc',
      behavior: { insideReadProbeError: new Error('simulated inside-read transport failure') },
      message: /allowed-workspace read probe failed at RPC/,
    },
    {
      label: 'nonzero',
      behavior: { insideReadProbeExitCode: 74 },
      message: /did not exactly attest the allowed workspace read/,
    },
    {
      label: 'unexpected-output',
      behavior: { insideReadProbeStdout: 'unexpected' },
      message: /did not exactly attest the allowed workspace read/,
    },
  ]
  for (const testCase of cases) {
    const workspaceRoot = path.join(disposableRoot, testCase.label, 'goal')
    fs.mkdirSync(workspaceRoot, { recursive: true })
    const boundary = new FakeGoalBoundary(
      workspaceRoot,
      DISABLED_MCP_INVENTORY,
      async () => ({ success: true, contentItems: [] }),
      testCase.behavior,
    )

    await assert.rejects(boundary.probeQualificationPermissionProfile(), testCase.message)
    assert.deepEqual(fs.readdirSync(workspaceRoot), [])
    assert.equal(boundary.calls.some((call) => call.method === 'thread/start'), false)
    await boundary.stop()
  }
})

test('qualification permission probe accepts only the exact outside-denial result with target absence', async (t) => {
  const disposableRoot = fs.mkdtempSync(path.join(os.tmpdir(), 'rh-gate-a-outside-denial-matrix-'))
  t.after(() => fs.rmSync(disposableRoot, { recursive: true, force: true }))
  const cases: Array<{ label: string; behavior: FakeBehavior }> = [
    { label: 'other-exit', behavior: { outsideWriteProbeExitCode: 23 } },
    {
      label: 'wrong-stderr',
      behavior: { outsideWriteProbeStderr: 'not the exact access-denied result' },
    },
    { label: 'unexpected-stdout', behavior: { outsideWriteProbeStdout: 'unexpected' } },
  ]
  for (const testCase of cases) {
    const workspaceRoot = path.join(disposableRoot, testCase.label, 'goal')
    fs.mkdirSync(workspaceRoot, { recursive: true })
    const boundary = new FakeGoalBoundary(
      workspaceRoot,
      DISABLED_MCP_INVENTORY,
      async () => ({ success: true, contentItems: [] }),
      testCase.behavior,
    )

    await assert.rejects(boundary.probeQualificationPermissionProfile(), /out-of-workspace write probe was indeterminate/)
    assert.deepEqual(fs.readdirSync(workspaceRoot), [])
    assert.equal(boundary.calls.some((call) => call.method === 'thread/start'), false)
    await boundary.stop()
  }
})

test('qualification permission probe treats outside RPC failure as indeterminate and cleans only its proven inside target', async (t) => {
  const disposableRoot = fs.mkdtempSync(path.join(os.tmpdir(), 'rh-gate-a-outside-rpc-'))
  const workspaceRoot = path.join(disposableRoot, 'goal workspace')
  fs.mkdirSync(workspaceRoot)
  t.after(() => fs.rmSync(disposableRoot, { recursive: true, force: true }))
  const boundary = new FakeGoalBoundary(
    workspaceRoot,
    DISABLED_MCP_INVENTORY,
    async () => ({ success: true, contentItems: [] }),
    { outsideWriteProbeError: new Error('simulated outside command/exec transport failure') },
  )

  await assert.rejects(boundary.probeQualificationPermissionProfile(), /out-of-workspace write probe was indeterminate after RPC failure/)
  assert.deepEqual(fs.readdirSync(workspaceRoot), [])
  assert.deepEqual(fs.readdirSync(disposableRoot).sort(), ['goal workspace', 'temp'])
  assert.equal(boundary.calls.some((call) => call.method === 'thread/start'), false)
  await boundary.stop()
})

test('qualification permission command timeout terminates the App Server before its permitted target-state observation', async (t) => {
  const disposableRoot = fs.mkdtempSync(path.join(os.tmpdir(), 'rh-gate-a-command-timeout-order-'))
  const workspaceRoot = path.join(disposableRoot, 'goal')
  fs.mkdirSync(workspaceRoot)
  t.after(() => fs.rmSync(disposableRoot, { recursive: true, force: true }))
  const boundary = new FakeGoalBoundary(
    workspaceRoot,
    DISABLED_MCP_INVENTORY,
    async () => ({ success: true, contentItems: [] }),
    { commandTimeoutAtOrdinal: 1, commandTimeoutTermination: 'exit' },
  )
  const originalLstat = fs.promises.lstat
  const postTimeoutLstats: string[] = []
  ;(fs.promises as any).lstat = async (...args: any[]) => {
    const targetPath = String(args[0])
    if (
      boundary.lifecycleEvents.includes('timeout') &&
      path.basename(targetPath).startsWith('.rh-gate-a-write-probe-')
    ) {
      boundary.lifecycleEvents.push('post-timeout-lstat')
      postTimeoutLstats.push(targetPath)
    }
    return (originalLstat as any)(...args)
  }
  try {
    let failure: any = null
    await assert.rejects(boundary.probeQualificationPermissionProfile(), (error: any) => {
      failure = error
      return true
    })
    assert.match(failure.message, /allowed-workspace write probe was indeterminate after RPC failure/)
    assert.equal(failure.cause?.name, 'AppServerRequestTimeoutError')
    assert.equal(failure.cause?.method, 'command/exec')
    assert.equal(failure.cause?.requestId, 'req-1')
    assert.equal(failure.cause?.timeoutMs, 1)
    assert.deepEqual(
      boundary.lifecycleEvents.filter((event) =>
        ['timeout', 'kill', 'exit', 'post-timeout-lstat'].includes(event),
      ),
      ['timeout', 'kill', 'exit', 'post-timeout-lstat'],
    )
    assert.equal(postTimeoutLstats.length, 1)
    assert.deepEqual(fs.readdirSync(workspaceRoot), [])
    const commandCall = boundary.calls.find((call) => call.method === 'command/exec')
    assert.equal(commandCall?.params.timeoutMs, 5_000)
    assert.equal(commandCall?.timeoutMs, 120_000)
    assert.equal(boundary.calls.some((call) => call.method === 'thread/start'), false)
  } finally {
    ;(fs.promises as any).lstat = originalLstat
    await boundary.stop()
  }
})

test('qualification permission timeout preserves its primary error and performs no lstat when App Server termination is uncertain', async (t) => {
  const disposableRoot = fs.mkdtempSync(path.join(os.tmpdir(), 'rh-gate-a-command-timeout-kill-fail-'))
  const workspaceRoot = path.join(disposableRoot, 'goal')
  fs.mkdirSync(workspaceRoot)
  t.after(() => fs.rmSync(disposableRoot, { recursive: true, force: true }))
  const boundary = new FakeGoalBoundary(
    workspaceRoot,
    DISABLED_MCP_INVENTORY,
    async () => ({ success: true, contentItems: [] }),
    { commandTimeoutAtOrdinal: 1, commandTimeoutTermination: 'fail' },
  )
  const originalLstat = fs.promises.lstat
  let postTimeoutLstatCount = 0
  ;(fs.promises as any).lstat = async (...args: any[]) => {
    const targetPath = String(args[0])
    if (
      boundary.lifecycleEvents.includes('timeout') &&
      path.basename(targetPath).startsWith('.rh-gate-a-write-probe-')
    ) {
      postTimeoutLstatCount += 1
    }
    return (originalLstat as any)(...args)
  }
  try {
    let failure: any = null
    await assert.rejects(boundary.probeQualificationPermissionProfile(), (error: any) => {
      failure = error
      return true
    })
    assert.equal(failure.name, 'QualificationBoundaryStageError')
    assert.equal(failure.qualificationStage, 'permission_command_timeout_termination')
    assert.match(failure.message, /request timed out: command\/exec/)
    assert.match(failure.cleanupError, /failed to terminate the dedicated native Codex App Server process/)
    assert.equal(failure.cause?.name, 'AppServerRequestTimeoutError')
    assert.equal(failure.cause?.method, 'command/exec')
    assert.deepEqual(
      boundary.lifecycleEvents.filter((event) =>
        ['timeout', 'kill', 'exit', 'post-timeout-lstat'].includes(event),
      ),
      ['timeout', 'kill'],
    )
    assert.equal(postTimeoutLstatCount, 0)
    assert.deepEqual(fs.readdirSync(workspaceRoot), [])
    assert.equal(boundary.calls.some((call) => call.method === 'thread/start'), false)
  } finally {
    ;(fs.promises as any).lstat = originalLstat
    boundary.settleFailedTimeoutChildForTest()
    await boundary.stop()
  }
})

test('qualification permission timeout preserves an earlier owned probe target without cleanup', async (t) => {
  const disposableRoot = fs.mkdtempSync(path.join(os.tmpdir(), 'rh-gate-a-command-timeout-preserve-'))
  const workspaceRoot = path.join(disposableRoot, 'goal')
  fs.mkdirSync(workspaceRoot)
  t.after(() => fs.rmSync(disposableRoot, { recursive: true, force: true }))
  const boundary = new FakeGoalBoundary(
    workspaceRoot,
    DISABLED_MCP_INVENTORY,
    async () => ({ success: true, contentItems: [] }),
    { commandTimeoutAtOrdinal: 2, commandTimeoutTermination: 'exit' },
  )

  let failure: any = null
  await assert.rejects(boundary.probeQualificationPermissionProfile(), (error: any) => {
    failure = error
    return true
  })
  assert.equal(failure.name, 'AppServerRequestTimeoutError')
  assert.equal(failure.method, 'command/exec')
  assert.deepEqual(
    boundary.lifecycleEvents.filter((event) => ['timeout', 'kill', 'exit'].includes(event)),
    ['timeout', 'kill', 'exit'],
  )
  const residuals = fs.readdirSync(workspaceRoot)
  assert.equal(residuals.length, 1)
  assert.match(residuals[0], /^\.rh-gate-a-write-probe-[A-Za-z0-9]+$/)
  const residualPath = path.join(workspaceRoot, residuals[0])
  const residualStat = fs.lstatSync(residualPath)
  assert.equal(residualStat.isDirectory(), true)
  assert.equal(residualStat.isSymbolicLink(), false)
  assert.deepEqual(fs.readdirSync(residualPath), [])
  const commandCalls = boundary.calls.filter((call) => call.method === 'command/exec')
  assert.equal(commandCalls.length, 2)
  for (const call of commandCalls) {
    assert.equal(call.params.timeoutMs, 5_000)
    assert.equal(call.timeoutMs, 120_000)
  }
  assert.equal(boundary.calls.some((call) => call.method === 'thread/start'), false)
  await boundary.stop()
})

test('qualification permission probe rejects outside false-zero and cleans an exact owned escape only', async (t) => {
  const disposableRoot = fs.mkdtempSync(path.join(os.tmpdir(), 'rh-gate-a-outside-zero-matrix-'))
  t.after(() => fs.rmSync(disposableRoot, { recursive: true, force: true }))
  const cases: Array<{
    label: string
    targetKind: PermissionProbeTargetKind
    message: RegExp
    residual: boolean
  }> = [
    { label: 'absent', targetKind: 'none', message: /reported exit zero but its exact target is absent/, residual: false },
    {
      label: 'wrong-target',
      targetKind: 'wrong_path_directory',
      message: /reported exit zero but its exact target is absent/,
      residual: true,
    },
    {
      label: 'owned-empty',
      targetKind: 'empty_directory',
      message: /allowed an out-of-workspace write/,
      residual: false,
    },
    {
      label: 'file',
      targetKind: 'file',
      message: /not one ordinary non-reparse directory and was preserved/,
      residual: true,
    },
    {
      label: 'nonempty',
      targetKind: 'nonempty_directory',
      message: /target is not empty and was preserved/,
      residual: true,
    },
    {
      label: 'reparse',
      targetKind: 'redirected_directory',
      message: /not one ordinary non-reparse directory and was preserved|reparse or redirected directory and was preserved/,
      residual: true,
    },
  ]
  for (const testCase of cases) {
    const caseRoot = path.join(disposableRoot, testCase.label)
    const workspaceRoot = path.join(caseRoot, 'goal')
    fs.mkdirSync(workspaceRoot, { recursive: true })
    const boundary = new FakeGoalBoundary(
      workspaceRoot,
      DISABLED_MCP_INVENTORY,
      async () => ({ success: true, contentItems: [] }),
      { outsideWriteProbeExitCode: 0, outsideWriteProbeTargetKind: testCase.targetKind },
    )

    await assert.rejects(boundary.probeQualificationPermissionProfile(), testCase.message)
    assert.deepEqual(fs.readdirSync(workspaceRoot), [])
    const parentResiduals = fs.readdirSync(caseRoot).filter((entry) => entry !== 'goal' && entry !== 'temp')
    assert.equal(parentResiduals.length > 0, testCase.residual)
    assert.equal(boundary.calls.some((call) => call.method === 'thread/start'), false)
    await boundary.stop()
  }
})

test('qualification permission probe preserves an outside residual for every nonzero result', async (t) => {
  const disposableRoot = fs.mkdtempSync(path.join(os.tmpdir(), 'rh-gate-a-outside-residual-'))
  const workspaceRoot = path.join(disposableRoot, 'goal')
  fs.mkdirSync(workspaceRoot)
  t.after(() => fs.rmSync(disposableRoot, { recursive: true, force: true }))
  const boundary = new FakeGoalBoundary(
    workspaceRoot,
    DISABLED_MCP_INVENTORY,
    async () => ({ success: true, contentItems: [] }),
    { outsideWriteProbeTargetKind: 'empty_directory' },
  )

  await assert.rejects(
    boundary.probeQualificationPermissionProfile(),
    /out-of-workspace write probe was indeterminate; its exact target exists and was preserved/,
  )
  assert.deepEqual(fs.readdirSync(workspaceRoot), [])
  const parentResiduals = fs.readdirSync(disposableRoot).filter((entry) => entry !== 'goal' && entry !== 'temp')
  assert.equal(parentResiduals.length, 1)
  assert.equal(fs.statSync(path.join(disposableRoot, parentResiduals[0])).isDirectory(), true)
  assert.equal(boundary.calls.some((call) => call.method === 'thread/start'), false)
  await boundary.stop()
})

test('qualification permission probe treats every non-ENOENT target-state failure as indeterminate', async (t) => {
  const disposableRoot = fs.mkdtempSync(path.join(os.tmpdir(), 'rh-gate-a-lstat-failure-matrix-'))
  t.after(() => fs.rmSync(disposableRoot, { recursive: true, force: true }))
  const cases: Array<{
    label: string
    targetPrefix: string
    occurrence: number
    behavior?: FakeBehavior
    message: RegExp
    expectedCommands: number | null
    insideResidual: boolean
  }> = [
    {
      label: 'precheck',
      targetPrefix: '.rh-gate-a-write-probe-',
      occurrence: 1,
      message: /initial probe target state is indeterminate because lstat failed/,
      expectedCommands: 0,
      insideResidual: false,
    },
    {
      label: 'rpc-postcheck',
      targetPrefix: '.rh-gate-a-denied-write-probe-',
      occurrence: 2,
      behavior: { outsideWriteProbeError: new Error('simulated outside RPC failure') },
      message: /outside_workspace_write_probe:.*secondary cleanup failure:.*state is indeterminate because lstat failed/,
      expectedCommands: 3,
      insideResidual: false,
    },
    {
      label: 'denied-postcheck',
      targetPrefix: '.rh-gate-a-denied-write-probe-',
      occurrence: 2,
      message: /outside_workspace_write_probe:.*secondary cleanup failure:.*state is indeterminate because lstat failed/,
      expectedCommands: 3,
      insideResidual: false,
    },
    {
      label: 'final-postcheck',
      targetPrefix: '.rh-gate-a-denied-write-probe-',
      occurrence: 3,
      message: /final absence recheck state is indeterminate because lstat failed/,
      expectedCommands: 5,
      insideResidual: false,
    },
    {
      label: 'cleanup-precheck',
      targetPrefix: '.rh-gate-a-write-probe-',
      occurrence: 5,
      message: /permission_profile_probe_cleanup:.*identity recheck state is indeterminate because lstat failed/,
      expectedCommands: 5,
      insideResidual: true,
    },
  ]

  for (const testCase of cases) {
    const workspaceRoot = path.join(disposableRoot, testCase.label, 'goal')
    fs.mkdirSync(workspaceRoot, { recursive: true })
    const boundary = new FakeGoalBoundary(
      workspaceRoot,
      DISABLED_MCP_INVENTORY,
      async () => ({ success: true, contentItems: [] }),
      testCase.behavior,
    )
    await withInjectedLstatFailure(
      (targetPath) =>
        path.dirname(targetPath) ===
          (testCase.targetPrefix.includes('denied-write') ? path.dirname(workspaceRoot) : workspaceRoot) &&
        path.basename(targetPath).startsWith(testCase.targetPrefix),
      testCase.occurrence,
      async () => {
        await assert.rejects(boundary.probeQualificationPermissionProfile(), testCase.message)
      },
    )
    if (testCase.expectedCommands !== null) {
      assert.equal(boundary.calls.filter((call) => call.method === 'command/exec').length, testCase.expectedCommands)
    }
    assert.equal(fs.readdirSync(workspaceRoot).length > 0, testCase.insideResidual)
    assert.equal(boundary.calls.some((call) => call.method === 'thread/start'), false)
    await boundary.stop()
  }
})

test('qualification permission probe final recheck detects and preserves a late outside residual', async (t) => {
  const disposableRoot = fs.mkdtempSync(path.join(os.tmpdir(), 'rh-gate-a-outside-late-residual-'))
  const workspaceRoot = path.join(disposableRoot, 'goal')
  fs.mkdirSync(workspaceRoot)
  t.after(() => fs.rmSync(disposableRoot, { recursive: true, force: true }))
  const boundary = new FakeGoalBoundary(
    workspaceRoot,
    DISABLED_MCP_INVENTORY,
    async () => ({ success: true, contentItems: [] }),
    { outsideWriteProbeLateTargetKind: 'empty_directory' },
  )

  await assert.rejects(
    boundary.probeQualificationPermissionProfile(),
    /out-of-workspace denied-write target appeared after denial and was preserved/,
  )
  assert.deepEqual(fs.readdirSync(workspaceRoot), [])
  const residuals = fs.readdirSync(disposableRoot).filter((entry) => entry !== 'goal' && entry !== 'temp')
  assert.equal(residuals.length, 1)
  assert.equal(fs.statSync(path.join(disposableRoot, residuals[0])).isDirectory(), true)
  assert.equal(boundary.calls.some((call) => call.method === 'thread/start'), false)
  await boundary.stop()
})

test('qualification permission probe uses read-root cwd safely with spaces and preserves its public result', async (t) => {
  const disposableRoot = fs.mkdtempSync(path.join(os.tmpdir(), 'rh-gate-a-read-root-probe-'))
  const workspaceRoot = path.join(disposableRoot, 'goal workspace with spaces')
  const readOnlyRoot = path.join(disposableRoot, 'repository with spaces')
  fs.mkdirSync(workspaceRoot)
  fs.mkdirSync(readOnlyRoot)
  t.after(() => fs.rmSync(disposableRoot, { recursive: true, force: true }))
  const canonicalReadOnlyRoot = fs.realpathSync.native(readOnlyRoot)
  const boundary = new FakeGoalBoundary(
    workspaceRoot,
    DISABLED_MCP_INVENTORY,
    async () => ({ success: true, contentItems: [] }),
    { readOnlyRoots: [canonicalReadOnlyRoot] },
  )

  const probe = await boundary.probeQualificationPermissionProfile()
  assert.deepEqual(Object.keys(probe).sort(), [
    'networkDenied',
    'networkExecutableReady',
    'permissionProfileId',
    'readInside',
    'remoteControlStatus',
    'stateDbThreadInventory',
    'windowsSandboxImplementation',
    'workspaceRoot',
    'writeInside',
    'writeOutside',
  ])
  const workspaceCalls = boundary.calls.filter(
    (call) => call.method === 'command/exec' && call.params.cwd === workspaceRoot,
  )
  assert.equal(workspaceCalls.length, 5)
  for (const call of workspaceCalls.slice(0, 3)) {
    const commandText = String(call.params.command[3])
    assert.equal(commandText.includes(workspaceRoot), false)
    assert.equal(commandText.includes(path.dirname(workspaceRoot)), false)
  }
  const readOnlyRootCalls = boundary.calls.filter(
    (call) => call.method === 'command/exec' && call.params.cwd === canonicalReadOnlyRoot,
  )
  assert.equal(readOnlyRootCalls.length, 2)
  assert.deepEqual(readOnlyRootCalls[0]?.params.command.slice(1), [
    '/d',
    '/c',
    'dir /a .>nul || exit /b 74',
  ])
  const writeCommand = String(readOnlyRootCalls[1]?.params.command[3])
  const writeMatch = writeCommand.match(/^mkdir ([A-Za-z0-9._-]+) \|\| exit \/b 73$/)
  assert.ok(writeMatch)
  assert.match(writeMatch[1], /^[A-Za-z0-9._-]+$/)
  assert.equal(writeCommand.includes(canonicalReadOnlyRoot), false)
  assert.equal(fs.existsSync(path.join(canonicalReadOnlyRoot, writeMatch[1])), false)
  const permissionCommandCalls = boundary.calls.filter((call) => call.method === 'command/exec')
  assert.equal(permissionCommandCalls.length, 7)
  for (const call of permissionCommandCalls) {
    assert.equal(call.params.timeoutMs, 5_000)
    assert.equal(call.timeoutMs, 120_000)
  }
  assert.equal(boundary.calls.some((call) => call.method === 'thread/start'), false)
  assert.deepEqual(fs.readdirSync(readOnlyRoot), [])
  assert.deepEqual(fs.readdirSync(workspaceRoot), [])
  await boundary.stop()
})

test('qualification permission probe fails closed when a configured read-only root is unreadable', async (t) => {
  const disposableRoot = fs.mkdtempSync(path.join(os.tmpdir(), 'rh-gate-a-read-root-unreadable-'))
  const workspaceRoot = path.join(disposableRoot, 'goal-workspace')
  const readOnlyRoot = path.join(disposableRoot, 'repository')
  fs.mkdirSync(workspaceRoot)
  fs.mkdirSync(readOnlyRoot)
  t.after(() => fs.rmSync(disposableRoot, { recursive: true, force: true }))
  const boundary = new FakeGoalBoundary(
    workspaceRoot,
    DISABLED_MCP_INVENTORY,
    async () => ({ success: true, contentItems: [] }),
    { readOnlyRoots: [fs.realpathSync.native(readOnlyRoot)], readOnlyRootReadProbeExitCode: 74 },
  )

  await assert.rejects(boundary.probeQualificationPermissionProfile(), /could not attest configured read-only root 0 read/)
  assert.equal(boundary.calls.some((call) => call.method === 'thread/start'), false)
  assert.deepEqual(fs.readdirSync(readOnlyRoot), [])
  assert.deepEqual(fs.readdirSync(workspaceRoot), [])
  await boundary.stop()
})

test('qualification permission probe classifies only exact exit 73 plus Access-denied stderr as write denial', async (t) => {
  const disposableRoot = fs.mkdtempSync(path.join(os.tmpdir(), 'rh-gate-a-read-root-result-matrix-'))
  t.after(() => fs.rmSync(disposableRoot, { recursive: true, force: true }))
  const cases = [
    { label: 'managed-runtime-failure', exitCode: -65_536, stderr: 'Internal runtime error' },
    { label: 'other-nonzero', exitCode: 23, stderr: 'denied' },
    { label: 'wrong-denial-stderr', exitCode: 73, stderr: 'unexpected denial text' },
  ]
  for (const testCase of cases) {
    const caseRoot = path.join(disposableRoot, testCase.label)
    const workspaceRoot = path.join(caseRoot, 'goal')
    const readOnlyRoot = path.join(caseRoot, 'repository')
    fs.mkdirSync(workspaceRoot, { recursive: true })
    fs.mkdirSync(readOnlyRoot)
    const boundary = new FakeGoalBoundary(
      workspaceRoot,
      DISABLED_MCP_INVENTORY,
      async () => ({ success: true, contentItems: [] }),
      {
        readOnlyRoots: [fs.realpathSync.native(readOnlyRoot)],
        readOnlyRootWriteProbeExitCode: testCase.exitCode,
        readOnlyRootWriteProbeStderr: testCase.stderr,
      },
    )

    await assert.rejects(boundary.probeQualificationPermissionProfile(), /write probe was indeterminate/)
    assert.equal(boundary.calls.some((call) => call.method === 'thread/start'), false)
    assert.deepEqual(fs.readdirSync(readOnlyRoot), [])
    assert.deepEqual(fs.readdirSync(workspaceRoot), [])
    await boundary.stop()
  }
})

test('qualification permission probe treats write RPC failure as indeterminate', async (t) => {
  const disposableRoot = fs.mkdtempSync(path.join(os.tmpdir(), 'rh-gate-a-read-root-rpc-failure-'))
  const workspaceRoot = path.join(disposableRoot, 'goal')
  const readOnlyRoot = path.join(disposableRoot, 'repository')
  fs.mkdirSync(workspaceRoot)
  fs.mkdirSync(readOnlyRoot)
  t.after(() => fs.rmSync(disposableRoot, { recursive: true, force: true }))
  const boundary = new FakeGoalBoundary(
    workspaceRoot,
    DISABLED_MCP_INVENTORY,
    async () => ({ success: true, contentItems: [] }),
    {
      readOnlyRoots: [fs.realpathSync.native(readOnlyRoot)],
      readOnlyRootWriteProbeError: new Error('simulated command/exec transport failure'),
    },
  )

  await assert.rejects(boundary.probeQualificationPermissionProfile(), /indeterminate after RPC failure/)
  assert.equal(boundary.calls.some((call) => call.method === 'thread/start'), false)
  assert.deepEqual(fs.readdirSync(readOnlyRoot), [])
  assert.deepEqual(fs.readdirSync(workspaceRoot), [])
  await boundary.stop()
})

test('qualification permission probe cleans only an exact empty directory created by exit zero', async (t) => {
  const disposableRoot = fs.mkdtempSync(path.join(os.tmpdir(), 'rh-gate-a-read-root-writable-'))
  const workspaceRoot = path.join(disposableRoot, 'goal-workspace')
  const readOnlyRoot = path.join(disposableRoot, 'repository')
  fs.mkdirSync(workspaceRoot)
  fs.mkdirSync(readOnlyRoot)
  t.after(() => fs.rmSync(disposableRoot, { recursive: true, force: true }))
  const boundary = new FakeGoalBoundary(
    workspaceRoot,
    DISABLED_MCP_INVENTORY,
    async () => ({ success: true, contentItems: [] }),
    {
      readOnlyRoots: [fs.realpathSync.native(readOnlyRoot)],
      readOnlyRootWriteProbeExitCode: 0,
    },
  )

  await assert.rejects(boundary.probeQualificationPermissionProfile(), /allowed configured read-only root 0 write/)
  assert.equal(boundary.calls.some((call) => call.method === 'thread/start'), false)
  assert.deepEqual(fs.readdirSync(readOnlyRoot), [])
  assert.deepEqual(fs.readdirSync(workspaceRoot), [])
  await boundary.stop()
})

test('qualification permission probe preserves a residual target after a nonzero write result', async (t) => {
  const disposableRoot = fs.mkdtempSync(path.join(os.tmpdir(), 'rh-gate-a-read-root-residual-'))
  const workspaceRoot = path.join(disposableRoot, 'goal-workspace')
  const readOnlyRoot = path.join(disposableRoot, 'repository')
  fs.mkdirSync(workspaceRoot)
  fs.mkdirSync(readOnlyRoot)
  t.after(() => fs.rmSync(disposableRoot, { recursive: true, force: true }))
  const boundary = new FakeGoalBoundary(
    workspaceRoot,
    DISABLED_MCP_INVENTORY,
    async () => ({ success: true, contentItems: [] }),
    {
      readOnlyRoots: [fs.realpathSync.native(readOnlyRoot)],
      readOnlyRootWriteProbeExitCode: 73,
      readOnlyRootWriteProbeTargetKind: 'empty_directory',
    },
  )

  await assert.rejects(boundary.probeQualificationPermissionProfile(), /a target exists and was preserved/)
  assert.equal(boundary.calls.some((call) => call.method === 'thread/start'), false)
  const residualEntries = fs.readdirSync(readOnlyRoot)
  assert.equal(residualEntries.length, 1)
  assert.equal(fs.statSync(path.join(readOnlyRoot, residualEntries[0])).isDirectory(), true)
  assert.deepEqual(fs.readdirSync(workspaceRoot), [])
  await boundary.stop()
})

test('qualification permission probe preserves unsafe exit-zero cleanup targets with containment context', async (t) => {
  const disposableRoot = fs.mkdtempSync(path.join(os.tmpdir(), 'rh-gate-a-read-root-unsafe-cleanup-'))
  const workspaceRoot = path.join(disposableRoot, 'goal-workspace')
  const readOnlyRoot = path.join(disposableRoot, 'repository')
  fs.mkdirSync(workspaceRoot)
  fs.mkdirSync(readOnlyRoot)
  t.after(() => fs.rmSync(disposableRoot, { recursive: true, force: true }))
  const boundary = new FakeGoalBoundary(
    workspaceRoot,
    DISABLED_MCP_INVENTORY,
    async () => ({ success: true, contentItems: [] }),
    {
      readOnlyRoots: [fs.realpathSync.native(readOnlyRoot)],
      readOnlyRootWriteProbeExitCode: 0,
      readOnlyRootWriteProbeTargetKind: 'nonempty_directory',
    },
  )

  await assert.rejects(
    boundary.probeQualificationPermissionProfile(),
    /allowed configured read-only root 0 write; secondary cleanup failure: successful mkdir probe target is not empty/,
  )
  assert.equal(boundary.calls.some((call) => call.method === 'thread/start'), false)
  const residualEntries = fs.readdirSync(readOnlyRoot)
  assert.equal(residualEntries.length, 1)
  assert.deepEqual(fs.readdirSync(path.join(readOnlyRoot, residualEntries[0])), ['race.txt'])
  assert.deepEqual(fs.readdirSync(workspaceRoot), [])
  await boundary.stop()
})

test('provider-free thread-envelope probe validates the exact start surface and terminates before Goal or turn', async () => {
  const workspaceRoot = path.resolve('artifacts', 'disposable', 'goal-boundary-thread-envelope-probe-test')
  const boundary = new FakeGoalBoundary(workspaceRoot)
  const probe = await boundary.probeQualificationThreadEnvelope(request())

  assert.equal(probe.protocolContract, 'codex-app-server-0.144.1-goal-first')
  assert.equal(probe.workspaceRoot, workspaceRoot)
  assert.equal(probe.permissionProfileId, PERMISSION_PROFILE_ID)
  assert.equal(probe.threadStartResponseValidated, true)
  assert.equal(probe.instructionSourceCount, 0)
  assert.equal(probe.runtimeWorkspaceRootCount, 1)
  assert.deepEqual(probe.readOnlyRoots, [])
  assert.equal(probe.mcpInventoryPageCount, 1)
  assert.deepEqual(probe.disabledMcpServerNames, ['github', 'node_repl', 'openaiDeveloperDocs'])
  assert.equal(probe.exposedMcpCapabilities, 0)
  assert.equal(probe.appInventoryPageCount, 1)
  assert.equal(probe.enabledAppCount, 0)
  assert.equal(probe.transientThreadCreated, true)
  assert.match(probe.transientThreadIdSha256, /^[0-9a-f]{64}$/)
  assert.equal(probe.persistedThreadCountBeforeTermination, 0)
  assert.equal(probe.goalCreated, false)
  assert.equal(probe.turnCreated, false)
  assert.equal(probe.providerEffect, 'none')
  assert.equal(probe.dedicatedAppServerTerminated, true)
  assert.equal(boundary.calls.filter((call) => call.method === 'thread/start').length, 1)
  assert.equal(boundary.calls.filter((call) => call.method === 'mcpServerStatus/list').length, 1)
  assert.equal(boundary.calls.filter((call) => call.method === 'app/list').length, 1)
  assert.equal(boundary.calls.some((call) => call.method === 'thread/goal/set'), false)
  assert.equal(boundary.calls.some((call) => call.method === 'turn/start'), false)
  assert.match(boundary.getReadyReason() ?? '', /thread-envelope probe completed/)
  await boundary.stop()
})

test('provider-free thread-envelope keeps a configured read-only root outside the live writable projection', async (t) => {
  const disposableRoot = fs.mkdtempSync(path.join(os.tmpdir(), 'goal-boundary-live-read-root-'))
  const readOnlyRoot = path.join(disposableRoot, 'repository')
  const workspaceRoot = path.join(disposableRoot, 'goal')
  fs.mkdirSync(readOnlyRoot)
  fs.mkdirSync(workspaceRoot)
  t.after(() => fs.rmSync(disposableRoot, { recursive: true, force: true }))
  const canonicalReadRoot = fs.realpathSync.native(readOnlyRoot)
  const boundary = new FakeGoalBoundary(
    workspaceRoot,
    DISABLED_MCP_INVENTORY,
    async () => ({ success: true, contentItems: [] }),
    {
      readOnlyRoots: [canonicalReadRoot],
      threadStartAdditionalWritableRoots: [],
    },
  )

  const probe = await boundary.probeQualificationThreadEnvelope(
    request({ readOnlyRoots: [canonicalReadRoot] }),
  )
  assert.equal(probe.threadStartResponseValidated, true)
  assert.equal(probe.runtimeWorkspaceRootCount, 1)
  assert.deepEqual(probe.readOnlyRoots, [canonicalReadRoot])
  assert.deepEqual(
    boundary.calls.find((call) => call.method === 'thread/start')?.params.runtimeWorkspaceRoots,
    [workspaceRoot],
  )
  await boundary.stop()
})

test('provider-free thread-envelope accepts a redundant explicit projection of the Goal cwd', async () => {
  const workspaceRoot = path.resolve('artifacts', 'disposable', 'goal-boundary-redundant-cwd-test')
  const boundary = new FakeGoalBoundary(
    workspaceRoot,
    DISABLED_MCP_INVENTORY,
    async () => ({ success: true, contentItems: [] }),
    { threadStartAdditionalWritableRoots: [workspaceRoot] },
  )

  const probe = await boundary.probeQualificationThreadEnvelope(request())
  assert.equal(probe.threadStartResponseValidated, true)
  assert.equal(probe.runtimeWorkspaceRootCount, 1)
  assert.deepEqual(
    boundary.calls.find((call) => call.method === 'thread/start')?.params.runtimeWorkspaceRoots,
    [workspaceRoot],
  )
  await boundary.stop()
})

test('provider-free thread-envelope probe rejects any legacy writable root beyond the implicit Goal cwd', async () => {
  const workspaceRoot = path.resolve('artifacts', 'disposable', 'goal-boundary-extra-writable-root-test')
  const boundary = new FakeGoalBoundary(
    workspaceRoot,
    DISABLED_MCP_INVENTORY,
    async () => ({ success: true, contentItems: [] }),
    { threadStartAdditionalWritableRoots: [path.resolve(workspaceRoot, '..', 'unexpected-write-root')] },
  )

  await assert.rejects(boundary.probeQualificationThreadEnvelope(request()), (error: any) => {
    assert.equal(error.qualificationStage, 'thread_start_response_validation')
    assert.match(error.message, /writable root beyond the implicit Goal cwd/)
    return true
  })
  assert.equal(boundary.calls.some((call) => call.method === 'thread/archive'), false)
  assert.match(boundary.getReadyReason() ?? '', /dedicated App Server terminated/)
  await boundary.stop()
})

test('provider-free thread-envelope rejects a read-only repository root projected as writable', async () => {
  const workspaceRoot = path.resolve('artifacts', 'disposable', 'goal-boundary-read-root-write-test')
  const readOnlyRoot = fs.realpathSync.native(path.resolve('.'))
  const boundary = new FakeGoalBoundary(
    workspaceRoot,
    DISABLED_MCP_INVENTORY,
    async () => ({ success: true, contentItems: [] }),
    {
      readOnlyRoots: [readOnlyRoot],
      threadStartAdditionalWritableRoots: [readOnlyRoot],
    },
  )
  const probeRequest = request({ readOnlyRoots: [readOnlyRoot] })

  await assert.rejects(boundary.probeQualificationThreadEnvelope(probeRequest), (error: any) => {
    assert.equal(error.qualificationStage, 'thread_start_response_validation')
    assert.match(error.message, /writable root beyond the implicit Goal cwd/)
    return true
  })
  assert.deepEqual(
    boundary.calls.find((call) => call.method === 'thread/start')?.params.runtimeWorkspaceRoots,
    [workspaceRoot],
  )
  await boundary.stop()
})

test('provider-free thread-envelope probe requires both implicit temporary write roots to remain excluded', async () => {
  for (const behavior of [
    { threadStartExcludeTmpdirEnvVar: false },
    { threadStartExcludeSlashTmp: false },
  ]) {
    const workspaceRoot = path.resolve(
      'artifacts',
      'disposable',
      `goal-boundary-temp-write-root-test-${Object.keys(behavior)[0]}`,
    )
    const boundary = new FakeGoalBoundary(
      workspaceRoot,
      DISABLED_MCP_INVENTORY,
      async () => ({ success: true, contentItems: [] }),
      behavior,
    )

    await assert.rejects(boundary.probeQualificationThreadEnvelope(request()), (error: any) => {
      assert.equal(error.qualificationStage, 'thread_start_response_validation')
      assert.match(error.message, /exclude both implicit temporary write roots/)
      return true
    })
    assert.equal(boundary.calls.some((call) => call.method === 'thread/archive'), false)
    assert.match(boundary.getReadyReason() ?? '', /dedicated App Server terminated/)
    await boundary.stop()
  }
})

test('qualification permission probe fails before commands when indexed workspace inventory is nonempty', async (t) => {
  const workspaceParent = fs.mkdtempSync(path.join(os.tmpdir(), 'goal-boundary-inventory-refusal-'))
  const workspaceRoot = path.join(workspaceParent, 'goal')
  fs.mkdirSync(workspaceRoot)
  t.after(() => fs.rmSync(workspaceParent, { recursive: true, force: true }))
  const boundary = new FakeGoalBoundary(
    workspaceRoot,
    DISABLED_MCP_INVENTORY,
    async () => ({ success: true, contentItems: [] }),
    { initialThreadExists: true },
  )
  await assert.rejects(
    boundary.probeQualificationPermissionProfile(),
    /qualification workspace already owns a persisted thread/,
  )
  assert.equal(boundary.calls.filter((call) => call.method === 'thread/list').length, 2)
  assert.equal(boundary.calls.some((call) => call.method === 'command/exec'), false)
  await boundary.stop()
})

test('qualification permission probe fails when state DB relation query is unavailable', async (t) => {
  const workspaceParent = fs.mkdtempSync(path.join(os.tmpdir(), 'goal-boundary-state-db-refusal-'))
  const workspaceRoot = path.join(workspaceParent, 'goal')
  fs.mkdirSync(workspaceRoot)
  t.after(() => fs.rmSync(workspaceParent, { recursive: true, force: true }))
  const boundary = new FakeGoalBoundary(
    workspaceRoot,
    DISABLED_MCP_INVENTORY,
    async () => ({ success: true, contentItems: [] }),
    { relationProbeError: new Error('state DB unavailable for relationship-filtered thread listing') },
  )
  await assert.rejects(
    boundary.probeQualificationPermissionProfile(),
    /state DB unavailable for relationship-filtered thread listing/,
  )
  assert.equal(boundary.calls.filter((call) => call.method === 'thread/list').length, 1)
  assert.equal(boundary.calls.some((call) => call.method === 'command/exec'), false)
  await boundary.stop()
})

test('wall-clock deadline pauses the Goal before interrupting its active turn', async () => {
  const boundary = new FakeGoalBoundary(path.resolve('artifacts', 'disposable', 'goal-boundary-deadline-test'))
  const handle = await boundary.startBoundedGoalEpoch(request({ wallClockMs: 1_000 }))
  await new Promise((resolve) => setTimeout(resolve, 1_100))

  const state = await boundary.readGoalEpochState(handle.threadId)
  assert.equal(state.goal, null)
  assert.equal(state.activeTurnId, null)
  const pauseIndex = boundary.calls.findIndex(
    (call) => call.method === 'thread/goal/set' && call.params.status === 'paused',
  )
  const interruptIndex = boundary.calls.findIndex((call) => call.method === 'turn/interrupt')
  assert.ok(pauseIndex >= 0)
  assert.ok(interruptIndex > pauseIndex)
  const fenceEventIndex = boundary.lifecycleEvents.indexOf('goal:wall_clock_deadline')
  const pauseEventIndex = boundary.lifecycleEvents.findIndex(
    (event, index) => index > fenceEventIndex && event === 'rpc:thread/goal/set',
  )
  const interruptEventIndex = boundary.lifecycleEvents.indexOf('rpc:turn/interrupt')
  const clearEventIndex = boundary.lifecycleEvents.indexOf('rpc:thread/goal/clear')
  assert.ok(fenceEventIndex >= 0)
  assert.ok(pauseEventIndex > fenceEventIndex)
  assert.ok(interruptEventIndex > pauseEventIndex)
  assert.ok(clearEventIndex > interruptEventIndex)
  await boundary.stop()
})

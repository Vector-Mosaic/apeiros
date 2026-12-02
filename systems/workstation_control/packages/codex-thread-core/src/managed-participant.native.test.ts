/**
 * Opt-in staging qualification of the real pinned App Server and code-mode host.
 * The private loopback provider scripts choices, not native lifecycle/history.
 * Select dist/managed-participant.native.test.js and supply all three inputs:
 * RH_MANAGED_NATIVE_CODEX, RH_MANAGED_NATIVE_MODEL_CATALOG and
 * RH_MANAGED_NATIVE_FIXTURE_ROOT (an existing empty disposable parent).
 * The staging runner owns the credentialless, loopback-only network namespace.
 * This establishes neither model understanding nor actual context compaction.
 * Its second model is a synthetic catalog alias for provider-free protocol
 * qualification; it is not an available model or production selection.
 * Optional RH_MANAGED_NATIVE_CORE_SOURCE_COMMIT + RH_MANAGED_NATIVE_CORE_PYTHON
 * select the installed real Core permission join and retain its original state.
 * The separate verify_managed_participant_control.py native verifier covers
 * abrupt supervisor loss and independently verifies its process-tree cleanup.
 */
import assert from 'node:assert/strict'
import fs from 'node:fs'
import { createHash, randomUUID } from 'node:crypto'
import { execFileSync } from 'node:child_process'
import { pathToFileURL } from 'node:url'
import http from 'node:http'
import path from 'node:path'
import test from 'node:test'

import {
  CodexAppServerBoundary,
  resolveGoalEpochInstructions,
  type CodexAppServerBoundaryOptions,
  type GoalEpochOperationContext,
} from './boundary.js'
import type {
  ManagedParticipantMaterializedIdentity,
  ManagedParticipantClosedCustody,
  ManagedParticipantCommandOutcome,
  ManagedParticipantCommandScope,
  ManagedParticipantCodeModeOutcome,
  ManagedParticipantItemPage,
  ManagedParticipantInputLocator,
  ManagedParticipantRequest,
  ManagedParticipantState,
} from './managed-participant.js'
import { managedRegistrationAdmissionReady } from './managed-participant.js'
import { prepareNativeCoreFixture, type NativeCoreFixture } from './managed-participant-core-fixture.js'

const MODEL = 'gpt-6.2-astra'
const CONTINUATION_MODEL = 'rh-fixture-synthetic-continuation-model'
const HISTORICAL_MODEL_POLICY = 'Your current account, model and actual available resources are unchanged.'
const CLI_VERSION = '0.169.0'
const CATALOG = 'systems/workstation_control/services/rh-mission-host/assets/codex-model-catalog.0.169.0.json'
const PROBE_TOOL = 'managed_fixture_probe'
const CALCULATION_TOOL = 'rh_mission_calculation'
const COMMAND_SOURCE = '/bin/sh ./command-probe.sh'
const CELL_CALL = 'helper-background-runtime'
const CELL_STARTED = 'MANAGED_NATIVE_CELL_STARTED'
const CELL_FINISHED = 'MANAGED_NATIVE_CELL_FINISHED:'
const STEER = {
  deliveryId: 'managed-native-attributed-input',
  text: 'Attributed fixture arrival: preserve the running command and its original result.',
}
const HELD_INPUT = {
  deliveryId: 'managed-native-held-owner-input',
  text: 'Attributed owner correction recorded while held: use the revised investigation premise on continuation.',
}
type Label = 'role1' | 'investigation' | 'helper' | 'calculation' | 'successor'
const boundedParticipant = (label: Label): boolean => !['role1', 'investigation'].includes(label)
type WireObject = Record<string, any>
type Gate = { promise: Promise<void>; release: () => void }

const THREAD_TURN_OBSERVATION_PENDING = 'active managed thread and latest turn read do not establish one current turn'

class PendingNativeThreadTurnObservation extends Error {}

function assertFreshFixtureState(state: Pick<ManagedParticipantState, 'freshness' | 'readErrors'>): void {
  // These two native reads are independent. A turn transition can leave their
  // observations inconsistent; it is still partial evidence, never fresh state.
  // Only an already-bounded observation loop may await another complete sample.
  if (state.freshness === 'partial' && state.readErrors.length === 1 &&
      state.readErrors[0].source === 'thread' && state.readErrors[0].reason === THREAD_TURN_OBSERVATION_PENDING) {
    throw new PendingNativeThreadTurnObservation(THREAD_TURN_OBSERVATION_PENDING)
  }
  assert.equal(state.freshness, 'fresh')
}

async function untilNativeObservation(predicate: () => boolean | Promise<boolean>,
  checkProvider: () => void, signal: AbortSignal, timeout = 20_000): Promise<void> {
  const deadline = Date.now() + timeout
  for (;;) {
    let observed = false
    try { observed = await predicate() } catch (error) {
      if (!(error instanceof PendingNativeThreadTurnObservation)) throw error
    }
    if (observed) { checkProvider(); return }
    checkProvider()
    signal.throwIfAborted()
    assert.ok(Date.now() < deadline, 'native fixture observation timed out')
    await new Promise(resolve => setTimeout(resolve, 20))
  }
}

test('native observation polling awaits fresh evidence after the exact thread/turn transition', async () => {
  const partial = { freshness: 'partial' as const,
    readErrors: [{ source: 'thread' as const, reason: THREAD_TURN_OBSERVATION_PENDING }] }
  // A direct read cannot use this partial observation as a passing assertion.
  assert.throws(() => assertFreshFixtureState(partial), PendingNativeThreadTurnObservation)
  let observations = 0
  let freshPredicateChecks = 0
  await untilNativeObservation(() => {
    observations += 1
    assertFreshFixtureState(observations === 1 ? partial : { freshness: 'fresh', readErrors: [] })
    freshPredicateChecks += 1
    return true
  }, () => {}, new AbortController().signal)
  assert.equal(observations, 2)
  assert.equal(freshPredicateChecks, 1)
})

test('native observation polling fails when the exact partial observation does not resolve', async () => {
  let observations = 0
  await assert.rejects(untilNativeObservation(() => {
    observations += 1
    assertFreshFixtureState({ freshness: 'partial',
      readErrors: [{ source: 'thread', reason: THREAD_TURN_OBSERVATION_PENDING }] })
    return true
  }, () => {}, new AbortController().signal, 0), /native fixture observation timed out/)
  assert.equal(observations, 1)
})

test('native observation polling preserves other failures and cancellation', async () => {
  const states: Array<Pick<ManagedParticipantState, 'freshness' | 'readErrors'>> = [
    { freshness: 'cached', readErrors: [{ source: 'thread', reason: THREAD_TURN_OBSERVATION_PENDING }] },
    { freshness: 'partial', readErrors: [{ source: 'thread', reason: 'different native failure' }] },
    { freshness: 'partial', readErrors: [{ source: 'control', reason: THREAD_TURN_OBSERVATION_PENDING }] },
    { freshness: 'partial', readErrors: [{ source: 'thread', reason: THREAD_TURN_OBSERVATION_PENDING },
      { source: 'commands', reason: 'command observation unavailable' }] },
  ]
  for (const state of states) {
    let observations = 0
    await assert.rejects(untilNativeObservation(() => {
      observations += 1
      assertFreshFixtureState(state)
      return true
    }, () => {}, new AbortController().signal), assert.AssertionError)
    assert.equal(observations, 1)
  }
  const assertion = new assert.AssertionError({ message: 'fixture custody assertion failed' })
  await assert.rejects(untilNativeObservation(() => { throw assertion },
    () => {}, new AbortController().signal), error => error === assertion)
  const providerFailure = new Error('fixture provider failed')
  await assert.rejects(untilNativeObservation(() => {
    assertFreshFixtureState({ freshness: 'partial',
      readErrors: [{ source: 'thread', reason: THREAD_TURN_OBSERVATION_PENDING }] })
    return true
  }, () => { throw providerFailure }, new AbortController().signal), error => error === providerFailure)
  const controller = new AbortController()
  const cancellation = new Error('fixture observation cancelled')
  controller.abort(cancellation)
  await assert.rejects(untilNativeObservation(() => {
    assertFreshFixtureState({ freshness: 'partial',
      readErrors: [{ source: 'thread', reason: THREAD_TURN_OBSERVATION_PENDING }] })
    return true
  }, () => {}, controller.signal), error => error === cancellation)
})

function gate(): Gate {
  let release!: () => void
  const promise = new Promise<void>(resolve => { release = resolve })
  return { promise, release }
}

function object(value: unknown): WireObject {
  return value !== null && typeof value === 'object' && !Array.isArray(value) ? value as WireObject : {}
}

function closedFailure(phase: string, error: unknown): Error {
  // Assertion diffs, provider payloads and native error strings can contain
  // complete instruction/history bodies. Follow only the bounded Error.cause
  // chain; do not attach raw causes, messages, assertion values or RPC data.
  const categories = new Set(['Error', 'AssertionError', 'TypeError', 'RangeError', 'SyntaxError',
    'AggregateError', 'JsonRpcResponseError', 'GoalEpochInitialContextAppendError',
    'GoalEpochStartEffectUnknownError', 'GoalEpochCancelledError', 'ManagedNativeFixtureFailure'])
  const methods = new Set(['initialize', 'thread/start', 'thread/resume', 'thread/read',
    'thread/inject_items', 'thread/items/list', 'thread/goal/get', 'thread/goal/set',
    'thread/managed/control', 'thread/managed/input', 'thread/managed/commands',
    'thread/managed/command', 'thread/managed/codeMode', 'turn/start', 'turn/steer', 'turn/interrupt'])
  const seen = new Set<Error>()
  const causes: Array<{ name: string; method: string | null; code: number | string | null;
    messageBytes: number; messageSha256: string; frames: string[] }> = []
  let current: unknown = error
  while (current instanceof Error && !seen.has(current) && causes.length < 4) {
    seen.add(current)
    const details = current as Error & { jsonRpcMethod?: unknown; jsonRpcCode?: unknown }
    const method = typeof details.jsonRpcMethod === 'string' && methods.has(details.jsonRpcMethod)
      ? details.jsonRpcMethod : null
    const code = typeof details.jsonRpcCode === 'number' && Number.isSafeInteger(details.jsonRpcCode)
      ? details.jsonRpcCode
      : typeof details.jsonRpcCode === 'string' && /^-?\d{1,8}$/.test(details.jsonRpcCode)
        ? details.jsonRpcCode : null
    // Closed basenames and numeric locations only, never function names or paths.
    const frames = (current.stack ?? '').split('\n').flatMap(line => {
      const match = /[/\\]((?:managed-participant\.native\.test|boundary)\.[jt]s):(\d{1,8}):(\d{1,8})\)?$/.exec(line)
      return match ? [`${match[1]}:${match[2]}:${match[3]}`] : []
    }).slice(0, 8)
    causes.push({ name: categories.has(current.name) ? current.name : 'Error', method, code,
      messageBytes: Buffer.byteLength(current.message, 'utf8'),
      messageSha256: createHash('sha256').update(current.message, 'utf8').digest('hex'), frames })
    current = current.cause
  }
  const causeRemainder = current === undefined || current === null ? null
    : current instanceof Error ? seen.has(current) ? 'cycle' : 'depth_limit' : 'non_error'
  const result = new Error(`Credentialless managed-native fixture failed in ${phase}. `
    + JSON.stringify({ causes, causeRemainder }))
  result.name = 'ManagedNativeFixtureFailure'
  return result
}

function requiredPath(name: string): string {
  const value = process.env[name]
  assert.ok(value && path.isAbsolute(value), 'fixture input must be an explicit absolute path')
  const resolved = fs.realpathSync(value)
  assert.equal(fs.lstatSync(value).isSymbolicLink(), false)
  return resolved
}

function outputFor(body: WireObject, callId: string, outputType: string): string {
  const output = body.input?.find((item: WireObject) => item.type === outputType && item.call_id === callId)?.output
  if (typeof output === 'string') return output
  assert.ok(Array.isArray(output) && output.every(item => item.type === 'input_text' && typeof item.text === 'string'))
  return output.map(item => item.text).join('\n')
}

function message(id: string): WireObject {
  return { type: 'message', id, role: 'assistant',
    content: [{ type: 'output_text', text: `Fixture step ${id} completed; retain the continuing assignment.` }] }
}

function custom(callId: string, input: string): WireObject {
  return { type: 'custom_tool_call', call_id: callId, namespace: 'functions', name: 'exec', input }
}

function commandCall(participant: Participant): WireObject {
  const code = '// @exec: {"yield_time_ms": 120000}\n'
    + `text(await tools.exec_command(${JSON.stringify({ cmd: COMMAND_SOURCE,
      workdir: participant.workspace, shell: '/bin/sh', login: false, yield_time_ms: 10000, max_output_tokens: 1000 })}));\n`
    + `text(await tools.${PROBE_TOOL}({participant:${JSON.stringify(participant.label)}}));`
  return custom(`${participant.label}-command`, code)
}

function writeResponse(response: http.ServerResponse, item: WireObject, id: string): void {
  const events = [
    { type: 'response.created', response: { id } },
    { type: 'response.output_item.done', item },
    { type: 'response.completed', response: { id, usage: {
      input_tokens: 0, input_tokens_details: null, output_tokens: 0, output_tokens_details: null, total_tokens: 0,
    } } },
  ]
  const payload = events.map(event => `event: ${event.type}\ndata: ${JSON.stringify(event)}\n\n`).join('')
  response.writeHead(200, { 'Content-Type': 'text/event-stream', 'Content-Length': Buffer.byteLength(payload) })
  response.end(payload)
}

/** Observe the real dispatch; every request goes unchanged to the native child. */
class ObservedNativeBoundary extends CodexAppServerBoundary {
  readonly methods: string[] = []
  readonly controlActions: string[] = []
  readonly resumes: Array<{ model: string; modelProvider: string; developerInstructions: string }> = []
  readonly resumedReasoningEfforts: string[] = []
  bindingFinished = false
  async assertRetainedUnarchived(threadId: string): Promise<void> {
    // The fixture owns this empty-origin Codex home. Both complete native lists
    // are bounded by its handful of participants; do not infer archive status
    // merely from thread/read succeeding or from the absence of an archive call.
    for (const archived of [false, true]) {
      const response = object(await this.request('thread/list', { archived, limit: 100,
        sourceKinds: ['cli', 'vscode', 'exec', 'appServer', 'subAgent', 'subAgentReview',
          'subAgentCompact', 'subAgentThreadSpawn', 'subAgentOther', 'unknown'] }))
      const page = object(response.result ?? response)
      assert.ok(Array.isArray(page.data))
      assert.equal(page.nextCursor, null)
      assert.equal(page.data.some((thread: WireObject) => thread.id === threadId), !archived)
    }
  }

  protected override request(method: string, params: unknown, signal?: AbortSignal, phase?: string): Promise<any> {
    this.methods.push(method)
    const input = object(params)
    if (method === 'thread/managed/control') this.controlActions.push(String(input.action))
    if (method === 'thread/resume') this.resumes.push({ model: input.model,
      modelProvider: input.modelProvider, developerInstructions: input.developerInstructions })
    if (method === 'thread/start') {
      assert.equal(object(input.config)['agents.enabled'], true)
      assert.equal(object(input.config)['features.multi_agent'], true)
      assert.equal(object(input.config)['features.multi_agent_v2.enabled'], true)
      assert.equal(input.historyMode, 'paginated')
      assert.equal(input.ephemeral, false)
      assert.ok(input.dynamicTools.some((tool: WireObject) => tool.name === PROBE_TOOL))
    }
    if (method === 'turn/start' || method === 'thread/inject_items' ||
        (method === 'thread/managed/control' && input.action === 'release') ||
        (method === 'thread/goal/set' && input.status === 'active')) {
      assert.equal(this.bindingFinished, true, 'native activation preceded durable identity binding')
    }
    return super.request(method, params, signal, phase).then(response => {
      if (method === 'thread/resume') {
        const result = object(object(response).result ?? response)
        assert.equal(result.reasoningEffort, 'ultra', 'native resume changed the selected reasoning policy')
        this.resumedReasoningEfforts.push(result.reasoningEffort)
      }
      return response
    })
  }
}

type Participant = {
  label: Label
  marker: string
  workspace: string
  boundary: ObservedNativeBoundary
  boundaryOptions: CodexAppServerBoundaryOptions
  expectedNativeCloses: number
  request: ManagedParticipantRequest
  identity: ManagedParticipantMaterializedIdentity | null
  commandScope: ManagedParticipantCommandScope | null
  bindingRelease: Gate
  providerGate: Gate
  finalReplyGate: Gate
  commandProbeRelease: Gate
  requests: number
  expectedModel: string
  originalProviderEffort: string | null
  modelContinuation: {
    originalRequestBytes: string
    developerClarification: string
    payloadVerified: boolean
    runtimePolicyText: string
  } | null
  probeCalls: number
  registrationAdmissionVerified: boolean
  commandSourceVerified: boolean
  codeModeCellId: string | null
  codeModeInitialOutput: string
  activeTurns: Set<string>
  completedTurns: Set<string>
  terminalTurns: Array<{ turnId: string; status: string }>
  nativeVersion: string | null
  nativeClosedBeforeCleanup: boolean
}

test('native managed roots retain commands while another Goal continues and persist attributed input', {
  skip: process.env.RH_MANAGED_NATIVE_CODEX ? false : 'requires the closed staging managed-native runtime selector',
  timeout: process.env.RH_MANAGED_NATIVE_CORE_SOURCE_COMMIT ? 300_000 : 180_000,
}, async t => {
  let phase = 'setup'
  let startupStep: string | null = null
  let lastStateDiagnostic: WireObject | null = null
  let lastCalculationStopDiagnostic: WireObject | null = null
  let root: string | null = null
  let coreFixture: NativeCoreFixture | null = null
  let providerFailure: Error | null = null
  let passed = false
  let cleaning = false
  let server: http.Server | null = null
  let priorHome: string | undefined
  let homeChanged = false
  const participants: Participant[] = []
  const calculationPlans = new Map<Label, WireObject>()
  const checkProvider = (): void => { if (providerFailure) throw providerFailure }
  const until = (predicate: () => boolean | Promise<boolean>, timeout = 20_000): Promise<void> =>
    untilNativeObservation(predicate, checkProvider, t.signal, timeout)
  const state = async (participant: Participant): Promise<ManagedParticipantState> => {
    assert.ok(participant.identity)
    const result = await participant.boundary.readManagedParticipantState(participant.identity.threadId, t.signal)
    lastStateDiagnostic = {
      participant: participant.label, freshness: result.freshness,
      readErrors: result.readErrors.map(item => ({ source: item.source,
        reasonBytes: Buffer.byteLength(item.reason, 'utf8'),
        reasonSha256: createHash('sha256').update(item.reason).digest('hex') })),
      activeTurnPresent: result.activeTurnId !== null, goalPresent: result.goal !== null,
      controlPresent: result.control !== null, commandCount: result.commands.length,
      held: result.control?.held ?? null, admittedTools: result.control?.admittedTools ?? null,
      activeInference: result.control?.activeInference ?? null,
      activeOwnerOperations: result.control?.activeOwnerOperations ?? null,
      unresolvedCodeModeCount: result.control?.unresolvedCodeModeExecutions.length ?? null,
      pendingOwnerOperations: result.pendingOwnerOperations,
    }
    assertFreshFixtureState(result)
    assert.ok(result.control)
    assert.equal(result.control.custodyId, participant.identity.custodyId)
    assert.equal(result.control.admittedToolCalls.length, result.control.admittedTools)
    return result
  }
  const safelyHeld = (value: ManagedParticipantState): boolean => value.control?.held === true &&
    value.control.admittedTools === 0 && value.control.activeInference === 0 &&
    value.control.unresolvedCodeModeExecutions.length === 0 &&
    value.control.activeOwnerOperations === 0 && value.pendingOwnerOperations === 0
  const heartbeat = (participant: Participant): number | null => {
    try {
      const value = fs.readFileSync(path.join(participant.workspace, 'command-heartbeat'), 'utf8').trim()
      // A concurrent shell write may briefly expose an empty file. Await the
      // next whole sample rather than inferring absence or another process ID.
      return /^\d+$/.test(value) ? Number(value) : null
    } catch (error) {
      if ((error as NodeJS.ErrnoException).code === 'ENOENT') return null
      throw error
    }
  }
  const heartbeatAdvances = async (participant: Participant): Promise<void> => {
    let before = heartbeat(participant)
    await until(() => { before = heartbeat(participant); return before !== null }, 5000)
    await until(() => { const current = heartbeat(participant); return current !== null && current > before! }, 5000)
    assert.equal(fs.existsSync(path.join(participant.workspace, 'command-terminated')), false)
  }
  const pages = async (participant: Participant): Promise<ManagedParticipantItemPage['data']> => {
    assert.ok(participant.identity)
    const rows: ManagedParticipantItemPage['data'][number][] = []
    const cursors = new Set<string>()
    let cursor: string | null = null
    let count = 0
    do {
      const page: ManagedParticipantItemPage = await participant.boundary.listManagedParticipantItems(
        participant.identity.threadId, { cursor, limit: 1, sortDirection: 'asc' }, t.signal)
      rows.push(...page.data)
      cursor = page.nextCursor
      count++
      assert.ok(count <= 256, 'unexpected native fixture history size')
      if (cursor !== null) {
        assert.equal(cursors.has(cursor), false, 'native history pagination did not advance')
        cursors.add(cursor)
      }
    } while (cursor !== null)
    assert.ok(count > 1, 'fixture did not exercise real native pagination')
    return rows
  }
  try {
    assert.equal(process.platform, 'linux', 'real native qualification belongs to Linux staging')
    for (const name of ['OPENAI_API_KEY', 'CODEX_API_KEY', 'OPENAI_ACCESS_TOKEN']) {
      assert.equal(Boolean(process.env[name]), false, 'fixture must not inherit provider credentials')
    }
    const native = requiredPath('RH_MANAGED_NATIVE_CODEX')
    const catalog = requiredPath('RH_MANAGED_NATIVE_MODEL_CATALOG')
    const parent = requiredPath('RH_MANAGED_NATIVE_FIXTURE_ROOT')
    assert.ok(fs.statSync(native).isFile() && fs.statSync(path.join(path.dirname(native), 'codex-code-mode-host')).isFile())
    assert.ok(fs.statSync(catalog).isFile() && fs.statSync(parent).isDirectory())
    assert.equal(fs.readdirSync(parent).length, 0, 'fixture parent must be freshly allocated')
    const repo = fs.realpathSync(path.resolve(path.dirname(catalog), '../../../../..'))
    assert.equal(catalog, path.join(repo, CATALOG))
    const authorityRoot = path.join(repo, 'docs/systems/mathematical_research/Instructions')
    root = fs.mkdtempSync(path.join(parent, 'managed-native-'))
    const codexHome = path.join(root, 'codex-home')
    fs.mkdirSync(codexHome, { mode: 0o700 })
    assert.equal(fs.existsSync(path.join(codexHome, 'auth.json')), false)
    // Use the production Host transformation, while keeping the thread package
    // independent of Host at compile time. The private synthetic catalog retains
    // the pinned model's native wire settings; it proves no new model capability.
    const { effectiveParticipantModelRequest } = await import(pathToFileURL(path.join(repo,
      'systems/workstation_control/services/rh-mission-host/dist/participant-model-policy.js')).href)
    const { deliverParticipantRuntimePolicy, participantRuntimePolicyText } = await import(pathToFileURL(path.join(repo,
      'systems/workstation_control/services/rh-mission-host/dist/participant-runtime-policy.js')).href)
    const { ParticipantOperationCustody } = await import(pathToFileURL(path.join(repo,
      'systems/workstation_control/services/rh-mission-host/dist/participant-results.js')).href)
    const runtimePolicyOperations = new ParticipantOperationCustody(path.join(root, 'runtime-policy-operations'))
    const catalogBytes = fs.readFileSync(catalog)
    // The immutable observed catalog supplies Ultra's explicit supported mapping.
    // Inspect these fields without inventing provider capability metadata.
    const pinnedModel = JSON.parse(catalogBytes.toString('utf8')).models
      .find((model: WireObject) => model.slug === MODEL) as WireObject
    assert.ok(pinnedModel)
    assert.equal(pinnedModel.multi_agent_reasoning_effort, 'xhigh')
    assert.ok(pinnedModel.supported_reasoning_levels.some((level: WireObject) => level.effort === 'ultra'))
    assert.ok(pinnedModel.supported_reasoning_levels.some((level: WireObject) => level.effort === 'xhigh'))
    const expectedPinnedWireEffort = 'xhigh'
    const catalogSha256 = createHash('sha256').update(catalogBytes).digest('hex')
    // The pinned incremental window keeps the original developer prefix. A
    // model-name change alone does not resend identical instructions. Give
    // the alias different instructions to exercise actual content replacement.
    const modelMessages = object(pinnedModel.model_messages)
    assert.equal(modelMessages.instructions_variables == null || Object.keys(modelMessages.instructions_variables).length === 0, true)
    assert.equal(typeof modelMessages.instructions_template, 'string')
    assert.equal(modelMessages.instructions_template.includes('{{ personality }}'), false)
    assert.equal(pinnedModel.base_instructions, modelMessages.instructions_template)
    const fixtureInstructionSuffix = '\n\nThis synthetic continuation uses the updated fixture model instructions.'
    const expectedModelInstructions = `<model_instructions>\nThe current model is ${CONTINUATION_MODEL}.\n`
      + 'The following instructions replace the previous base instructions:\n\n'
      + modelMessages.instructions_template + fixtureInstructionSuffix + '\n</model_instructions>'
    const expectedInstructionsSha256 = createHash('sha256').update(expectedModelInstructions).digest('hex')
    // Native catalogs contain exact i64 values beyond JavaScript's integer
    // precision. Use this fixture's existing Python boundary to preserve all
    // numeric values while adding only the synthetic alias; never round-trip
    // the catalog through JSON.parse/JSON.stringify.
    const fixtureCatalog = execFileSync('/usr/bin/python3', ['-B', '-c', `
import copy, json, sys
with open(sys.argv[1], encoding='utf-8') as source:
    catalog = json.load(source)
model, alias, instruction_suffix = sys.argv[2:]
assert model != alias and isinstance(catalog['models'], list)
original = [item for item in catalog['models'] if item['slug'] == model]
assert len(original) == 1 and not any(item['slug'] == alias for item in catalog['models'])
continuation = copy.deepcopy(original[0])
continuation.update(slug=alias, display_name='Synthetic native continuation fixture',
    description='Private loopback protocol fixture; not an available provider model.')
continuation['base_instructions'] += instruction_suffix
continuation['model_messages']['instructions_template'] += instruction_suffix
catalog['models'].append(continuation)
sys.stdout.buffer.write(json.dumps(catalog, ensure_ascii=False, allow_nan=False,
    separators=(',', ':')).encode('utf-8'))
`, catalog, MODEL, CONTINUATION_MODEL, fixtureInstructionSuffix], { stdio: ['ignore', 'pipe', 'pipe'] })
    const continuationCatalogRoot = path.join(root, 'synthetic-continuation-model')
    fs.mkdirSync(continuationCatalogRoot, { mode: 0o700 })
    const continuationCatalog = path.join(continuationCatalogRoot, 'model-catalog.json')
    fs.writeFileSync(continuationCatalog, fixtureCatalog, { flag: 'wx', mode: 0o400 })

    phase = 'loopback_provider'
    server = http.createServer(async (request, response) => {
      let runtimePolicyEvidence: WireObject | null = null
      try {
        assert.equal(request.method, 'POST')
        assert.equal(request.url, '/v1/responses')
        assert.equal(Boolean(request.headers.authorization), false, 'credential reached fixture provider')
        assert.ok(!request.headers['content-encoding'] || request.headers['content-encoding'] === 'identity')
        const chunks: Buffer[] = []
        let bytes = 0
        for await (const chunk of request) {
          bytes += chunk.length
          assert.ok(bytes < 8 * 1024 * 1024, 'fixture provider request exceeded its bound')
          chunks.push(Buffer.from(chunk))
        }
        const body = JSON.parse(Buffer.concat(chunks).toString('utf8')) as WireObject
        assert.ok(Array.isArray(body.input))
        const serialized = JSON.stringify(body.input)
        const matches = participants.filter(participant => serialized.includes(participant.marker))
        assert.equal(matches.length, 1, 'provider request did not identify one isolated participant')
        const participant = matches[0]!
        assert.equal(body.model, participant.expectedModel)
        assert.equal(participant.boundary.bindingFinished, true)
        const sequence = ++participant.requests
        assert.ok(sequence <= 32, 'unexpected native continuation count')
        if (participant.label === 'investigation' && sequence === 1) {
          const wireEffort = object(body.reasoning).effort
          assert.ok(['none', 'minimal', 'low', 'medium', 'high', 'xhigh', 'max', 'ultra'].includes(wireEffort))
          t.diagnostic(JSON.stringify({ phase: 'original_provider_policy', model: body.model,
            configuredNativeEffort: participant.boundaryOptions.goalPolicy!.reasoningEffort,
            providerWireEffort: wireEffort, catalogSha256,
            interpretation: 'Selected Ultra maps explicitly to catalog-supported xhigh; the native guard forbids fallback. This is loopback evidence, not account acceptance.' }))
          assert.equal(wireEffort, expectedPinnedWireEffort, 'pinned catalog/native effort mapping changed')
          participant.originalProviderEffort = wireEffort
        }
        if (participant.label === 'calculation' || participant.label === 'successor') {
          const plan = calculationPlans.get(participant.label)
          assert.ok(plan, 'the fixture must select its exact source before requesting the managed launch')
          if (sequence === 1) {
            const input = participant.label === 'successor'
              ? { action: 'register', plan: { ...plan, launch: true } } : { action: 'launch', plan }
            const request = `const request = ${JSON.stringify(input)}; `
            const invoke = `await tools.${CALCULATION_TOOL}(request)`
            writeResponse(response, custom(`${participant.label}-saved-work`,
              request + `const first = ${invoke}; const bytes = JSON.stringify(first); `
              + `if (!bytes.includes("native_launch") || bytes.includes("managed_calculation_launch")) throw Error("missing or unfiltered native receipt"); `
              + `text(${invoke});`), `${participant.label}-${sequence}`)
            return
          }
          assert.equal(sequence, 2, 'bounded saved-work participant unexpectedly requested more inference')
          const result = outputFor(body, `${participant.label}-saved-work`, 'custom_tool_call_output')
          assert.match(result, /existing_launch/, 'after discarding the first reply, retry returns the bound original')
          assert.doesNotMatch(result, /managed_calculation_launch/)
          writeResponse(response, message(`${participant.label}-saved-work-final`), `${participant.label}-${sequence}`)
          return
        }
        if (sequence === 1) {
          // Astra's pinned Responses Lite catalog is input additional_tools.
          const catalogTools: WireObject[] = body.input.filter((item: WireObject) => item.type === 'additional_tools')
            .flatMap((item: WireObject) => item.tools ?? [])
          fs.writeFileSync(path.join(root!, `provider-tools.${participant.label}.json`), JSON.stringify(catalogTools, null, 2) + '\n',
            { flag: 'wx', mode: 0o600 })
          const functions = catalogTools.find(tool => tool.type === 'namespace' && tool.name === 'functions')
          assert.equal(functions?.tools?.find((tool: WireObject) => tool.name === 'exec')?.type, 'custom')
          const collaboration = catalogTools.find(tool => tool.type === 'namespace' && tool.name === 'collaboration')
          const spawn = collaboration?.tools?.find((tool: WireObject) => tool.name === 'spawn_agent')
          assert.equal(spawn?.type, 'function', 'managed native assistants require the actual V2 collaboration namespace')
          assert.equal(spawn.parameters?.properties?.task_name?.type, 'string')
          assert.equal(spawn.parameters?.properties?.message?.type, 'string')
          assert.ok(spawn.parameters?.required?.includes('task_name'))
          assert.ok(spawn.parameters?.required?.includes('message'))
          writeResponse(response, custom(`${participant.label}-owner-probe`,
            (participant.label === 'role1' ? '// @exec: {"yield_time_ms": 120000}\n' : '') +
            `text(await tools.${PROBE_TOOL}({participant:${JSON.stringify(participant.label)}}));`), `${participant.label}-${sequence}`)
          return
        }
        if (sequence === 2) {
          assert.ok(outputFor(body, `${participant.label}-owner-probe`, 'custom_tool_call_output')
            .includes(`HOST_PROBE:${participant.label}`))
          assert.equal(participant.probeCalls, 1)
          if (participant.label === 'role1') assert.equal(participant.registrationAdmissionVerified, true)
          if (participant.label === 'helper') {
            // Pure JavaScript keeps working after the native execute wrapper
            // yields. No nested native tool guard can mask this cell's custody.
            // Pinned code-mode-protocol/description.rs and runtime/globals.rs
            // provide explicit yield_control and awaited setTimeout helpers.
            writeResponse(response, custom(CELL_CALL, '// @exec: {"yield_time_ms": 10000, "max_output_tokens": 200}\n' +
              `text(${JSON.stringify(CELL_STARTED)});\n` +
              'yield_control(); await new Promise(resolve => setTimeout(resolve, 5000));\n' +
              'let checksum = 0; for (let value = 1; value <= 1000; value++) checksum += value;\n' +
              `text(${JSON.stringify(CELL_FINISHED)} + JSON.stringify({checksum}));`), `${participant.label}-${sequence}`)
            return
          }
          writeResponse(response, message(`${participant.label}-first-final`), `${participant.label}-${sequence}`)
          return
        }
        if (participant.label === 'helper') {
          assert.equal(sequence, 3, 'bounded helper unexpectedly continued after its final')
          const output = outputFor(body, CELL_CALL, 'custom_tool_call_output')
          const cellId = /^Script running with cell ID ([^\r\n]+)\r?\n/m.exec(output)?.[1]
          assert.ok(cellId, 'pure runtime work did not actually yield')
          participant.codeModeCellId = cellId
          participant.codeModeInitialOutput = output
          await participant.finalReplyGate.promise
          writeResponse(response, message('helper-background-uncollected-final'), `${participant.label}-${sequence}`)
          return
        }
        if (sequence === 3) {
          if (participant.label === 'investigation') {
            await participant.providerGate.promise
            writeResponse(response, message('investigation-independent-final'), `${participant.label}-${sequence}`)
            return
          }
          // Both independent roots must be running before this actual command starts.
          await participant.providerGate.promise
          writeResponse(response, commandCall(participant), `${participant.label}-${sequence}`)
          return
        }
        if (participant.label === 'role1' && sequence === 4) {
          // A steer yields the active exec wrapper in 0.169 while its cell and
          // shell continue running. This request is admitted before parking.
          assert.equal(phase, 'active_tool_wait_input')
          assert.ok(body.input.some((item: WireObject) => item.role === 'user' &&
            Array.isArray(item.content) && item.content.some((part: WireObject) => part.text === STEER.text)))
          const output = outputFor(body, 'role1-command', 'custom_tool_call_output')
          const cellId = /^Script running with cell ID ([^\r\n]+)\r?\n/m.exec(output)?.[1]
          assert.ok(cellId, 'steering did not yield the running command cell')
          participant.codeModeCellId = cellId
          writeResponse(response, { type: 'function_call', namespace: 'functions', name: 'wait',
            call_id: 'role1-command-wait', arguments: JSON.stringify({ cell_id: cellId, yield_time_ms: 120000 }) },
          `role1-${sequence}`)
          return
        }
        if (participant.label === 'investigation') {
          if (sequence === 4) {
            // The next independent turn is held until its own Goal is parked.
            await participant.finalReplyGate.promise
            writeResponse(response, message('investigation-parked-final'), `${participant.label}-${sequence}`)
            return
          }
          assert.ok([5, 6, 7].includes(sequence), 'unexpected continued fixture request')
          assert.ok(serialized.includes(HELD_INPUT.text), 'released inference used a stale prompt without the held owner input')
          const continuation = participant.modelContinuation
          assert.ok(continuation, 'continued inference did not use the selected fixture policy')
          assert.equal(body.model, CONTINUATION_MODEL)
          assert.equal(participant.originalProviderEffort, expectedPinnedWireEffort)
          const resumedWireEffort = object(body.reasoning).effort
          assert.ok(['none', 'minimal', 'low', 'medium', 'high', 'xhigh', 'max', 'ultra'].includes(resumedWireEffort))
          t.diagnostic(JSON.stringify({ phase: 'resumed_provider_policy', model: body.model,
            configuredNativeEffort: participant.boundaryOptions.goalPolicy!.reasoningEffort,
            reportedNativeEfforts: participant.boundary.resumedReasoningEfforts,
            originalProviderWireEffort: participant.originalProviderEffort,
            providerWireEffort: resumedWireEffort, catalogSha256,
            limitation: 'Comparing wire mapping only; actual future-model effort semantics remain unqualified.' }))
          assert.equal(resumedWireEffort, participant.originalProviderEffort,
            'model continuation changed the actual provider wire effort')
          const developerItems = body.input.filter((item: WireObject) => item.role === 'developer')
          const developerMessages = developerItems
            .map((item: WireObject) => (Array.isArray(item.content)
              ? item.content.map((content: WireObject) => content.text ?? '') : [item.content ?? '']).join('\n'))
          const developerText = developerMessages.join('\n')
          runtimePolicyEvidence = { sequence,
            expectedPolicySha256: createHash('sha256').update(continuation.runtimePolicyText).digest('hex'),
            policies: developerMessages.flatMap((text: string, index: number) => text.startsWith('<rh_current_runtime_policy>')
              ? [{ index, nativeItemId: developerItems[index].id ?? null,
                sha256: createHash('sha256').update(text).digest('hex'), isCurrent: text === continuation.runtimePolicyText }] : []),
          }
          assert.equal(developerMessages.filter((text: string) => text === continuation.runtimePolicyText).length, 1,
            'first resumed provider payload must contain exactly the current policy at developer authority')
          const currentPolicyIndex = developerMessages.indexOf(continuation.runtimePolicyText)
          assert.equal(developerMessages.slice(currentPolicyIndex + 1).some((text: string) => text.startsWith('<rh_current_runtime_policy>')), false,
            'an older policy follows the current policy in resumed context')
          const modelInstructionItems = developerItems.filter((item: WireObject) =>
            Array.isArray(item.content) && item.content.some((part: WireObject) =>
              part.type === 'input_text' && part.text.startsWith('<model_instructions>')))
          const completeReplacementItems = modelInstructionItems.filter((item: WireObject) =>
            Array.isArray(item.content) && item.content.length === 1 &&
            item.content[0].text === expectedModelInstructions)
          const originalPrefixIndex = developerMessages.indexOf(modelMessages.instructions_template)
          t.diagnostic(JSON.stringify({ phase: 'resumed_developer_policy',
            customClarificationPresent: developerText.includes(continuation.developerClarification),
            currentRuntimePolicyDelivered: developerMessages.includes(continuation.runtimePolicyText),
            resumedSequence: sequence,
            developerMessageCount: developerMessages.length,
            originalModelPrefixPresent: originalPrefixIndex !== -1,
            developerModelUpdateCount: modelInstructionItems.length,
            completeCurrentModelInstructionsCount: completeReplacementItems.length,
            expectedModelUpdateBytes: Buffer.byteLength(expectedModelInstructions), expectedInstructionsSha256 }))
          if (sequence === 5) {
            assert.ok(originalPrefixIndex !== -1, 'resumed provider payload lost the original model instruction prefix')
            assert.equal(modelInstructionItems.length, 1, 'model change did not produce one native model-instruction update')
            assert.equal(completeReplacementItems.length, 1,
              'first resumed provider payload omitted the complete current model instructions at developer authority')
            assert.ok(originalPrefixIndex < developerItems.indexOf(completeReplacementItems[0]))
          } else assert.ok(modelInstructionItems.length <= 1, 'helper-only selection duplicated the model instruction update')
          assert.equal(JSON.stringify(participant.request), continuation.originalRequestBytes,
            'model continuation mutated the original saved request')
          continuation.payloadVerified = true
          // Fence the next continuation before returning this bounded response.
          assert.equal((await participant.boundary.holdManagedParticipant(participant.identity!.threadId)).held, true)
          writeResponse(response, message('investigation-held-input-consumed-final'), `${participant.label}-${sequence}`)
          return
        }
        assert.fail('held role1 cognition admitted another provider request')
      } catch (error) {
        fs.writeFileSync(path.join(root!, 'provider-failure.json'), JSON.stringify({ phase,
          name: error instanceof Error ? error.name : null,
          message: error instanceof Error ? error.message : String(error),
          stack: error instanceof Error ? error.stack : null, runtimePolicyEvidence }, null, 2) + '\n', { mode: 0o600 })
        providerFailure = closedFailure('provider_protocol', error)
        for (const participant of participants) {
          participant.providerGate.release()
          participant.bindingRelease.release()
          participant.finalReplyGate.release()
          participant.commandProbeRelease.release()
        }
        if (!response.headersSent) response.writeHead(500, { 'Content-Length': 0 })
        response.end()
      }
    })
    // Built-in openai's supported 426 fallback uses SSE without invented auth.
    server.on('upgrade', (request, socket) => {
      if (request.url !== '/v1/responses' || request.headers.authorization) {
        providerFailure = closedFailure('provider_websocket', new Error())
      }
      socket.end('HTTP/1.1 426 Upgrade Required\r\nContent-Length: 0\r\nConnection: close\r\n\r\n')
    })
    await new Promise<void>((resolve, reject) => {
      server!.once('error', reject)
      server!.listen(0, '127.0.0.1', resolve)
    })
    const address = server.address()
    assert.ok(address && typeof address !== 'string')
    fs.writeFileSync(path.join(codexHome, 'config.toml'), [
      `model = "${MODEL}"`, 'model_provider = "openai"', 'cli_auth_credentials_store = "file"',
      'project_root_markers = []', `openai_base_url = "http://127.0.0.1:${address.port}/v1"`, '',
    ].join('\n'), { flag: 'wx', mode: 0o600 })
    priorHome = process.env.CODEX_HOME
    process.env.CODEX_HOME = codexHome
    homeChanged = true

    const create = (label: Label): Participant => {
      const workspace = path.join(root!, label + '-workspace')
      const appServerCwd = path.join(root!, label + '-app-server')
      fs.mkdirSync(workspace)
      fs.mkdirSync(appServerCwd)
      const marker = `MANAGED_NATIVE_PARTICIPANT_${label.toUpperCase()}`
      const participant = { label, marker, workspace, identity: null, commandScope: null, bindingRelease: gate(),
        providerGate: gate(), finalReplyGate: gate(), commandProbeRelease: gate(), requests: 0, probeCalls: 0,
        expectedModel: MODEL, originalProviderEffort: null, modelContinuation: null,
        registrationAdmissionVerified: false, commandSourceVerified: false,
        codeModeCellId: null, codeModeInitialOutput: '',
        activeTurns: new Set<string>(), completedTurns: new Set<string>(), terminalTurns: [], nativeVersion: null,
        nativeClosedBeforeCleanup: false, expectedNativeCloses: 0 } as unknown as Participant
      const options: CodexAppServerBoundaryOptions = {
        restartOnUnexpectedExit: false,
        goalPolicy: { permissionProfileId: 'managed-native-fixture', expectedCliVersion: CLI_VERSION,
          expectedModelProvider: 'openai', expectedModel: MODEL, reasoningEffort: 'ultra', modelCatalogPath: catalog,
          // Production keeps the runtime inside its read-only release. This fixture
          // uses a separate immutable donor, which the command sandbox must also read.
          appServerCwd, protectedRoot: codexHome, readOnlyRoots: [repo, path.dirname(native)], networkAccess: false },
        trustedMcpServerIds: [], trustedAppIds: [],
        onGoalTermination: async () => undefined,
        onMissionFence: async () => undefined,
        async onManagedParticipantIdentityMaterialized(identity) {
          assert.equal(identity.executionId, `native-fixture-${label}`)
          assert.equal(identity.workspaceRoot, workspace)
          assert.equal(typeof identity.custodyId, 'string')
          assert.ok(identity.custodyId.length > 0)
          participant.identity = identity
          await participant.bindingRelease.promise
          participant.boundary.bindingFinished = true
        },
        async dynamicToolHandler(call, context: GoalEpochOperationContext) {
          if (call.tool === CALCULATION_TOOL) {
            assert.ok(label === 'calculation' || label === 'successor')
            assert.equal(call.threadId, participant.identity!.threadId)
            assert.equal(call.turnId, context.turnId)
            const input = object(call.arguments)
            assert.equal(input.action, label === 'successor' ? 'register' : 'launch')
            const { launch, ...plan } = object(input.plan)
            assert.equal(launch, label === 'successor' ? true : undefined)
            assert.deepEqual(plan, calculationPlans.get(label))
            const held = await participant.boundary.holdManagedParticipant(call.threadId)
            try {
              assert.equal(managedRegistrationAdmissionReady(held, { turnId: call.turnId, callId: call.callId }), true)
              const { managed_calculation_launch, ...response } = await calculationStore.requestLaunch(call.callId, binding(participant), plan,
                new calculationModule.CalculationRegistrationAttempt())
              return { success: true, contentItems: [{ type: 'inputText', text: JSON.stringify(response) }],
                ...(managed_calculation_launch ? { nativeCalculationLaunch: managed_calculation_launch } : {}) }
            } finally {
              await participant.boundary.releaseManagedParticipant(call.threadId)
            }
          }
          assert.equal(call.tool, PROBE_TOOL)
          assert.equal(object(call.arguments).participant, label)
          assert.equal(context.executionId, `native-fixture-${label}`)
          assert.equal(context.callerThreadId, participant.identity?.threadId)
          assert.equal(context.rootThreadId, participant.identity?.threadId)
          assert.equal(call.threadId, participant.identity?.threadId)
          assert.equal(call.turnId, context.turnId)
          assert.ok(call.callId.length > 0)
          assert.equal(context.parentThreadId, null)
          assert.equal(context.depth, 0)
          assert.equal(context.mode, boundedParticipant(label) ? 'turn' : 'goal')
          participant.probeCalls++
          if (label === 'role1') {
            assert.ok(participant.probeCalls <= 2)
            const commandProbe = participant.probeCalls === 2
            // The real native callback authenticates this exact registered Host
            // call. Its enclosing code-mode cell remains admitted while we hold
            // new admission; waiting for a zero tool count here would deadlock.
            try {
              const held = await participant.boundary.holdManagedParticipant(call.threadId)
              try {
                assert.equal(held.executionId, participant.identity!.executionId)
                assert.equal(held.custodyId, participant.identity!.custodyId)
                assert.equal(managedRegistrationAdmissionReady(held, {
                  turnId: call.turnId, callId: call.callId,
                }), true)
                const nested = held.admittedToolCalls.find(item => item.turnId === call.turnId && item.callId === call.callId)
                assert.ok(nested && nested.handler === 'dynamic' && nested.sourceCellId)
                const wrapper = held.admittedToolCalls.find(item => item.handler === 'code_mode_execute' &&
                  item.turnId === call.turnId && item.cellId === nested.sourceCellId)
                assert.ok(wrapper)
                assert.equal(wrapper.callId, commandProbe ? `${label}-command` : `${label}-owner-probe`)
                if (commandProbe) {
                  assert.ok(participant.commandScope)
                  const scope = await participant.boundary.captureManagedCommandScope(call.threadId)
                  assert.equal(scope.executionId, participant.identity!.executionId)
                  assert.equal(scope.custodyId, held.custodyId)
                  assert.equal(scope.commandSequence, participant.commandScope.commandSequence + 1)
                  assert.equal(scope.commandSequence, held.commandSequence)
                  // Select the original command from its owner census, without
                  // inferring identity or source from projected command display.
                  const census = await participant.boundary.listManagedCommands(call.threadId, {
                    custodyId: scope.custodyId, afterCommandSequence: participant.commandScope.commandSequence,
                    limit: 1, expectedSourceCommand: COMMAND_SOURCE,
                  }, t.signal)
                  assert.equal(census.executionId, scope.executionId)
                  assert.equal(census.custodyId, scope.custodyId)
                  assert.equal(census.afterCommandSequence, 0)
                  assert.equal(census.throughCommandSequence, scope.commandSequence)
                  assert.equal(census.nextAfterCommandSequence, scope.commandSequence)
                  assert.equal(census.hasMore, false)
                  assert.equal(census.commands.length, 1)
                  const command = census.commands[0]!
                  assert.equal(command.commandSequence, scope.commandSequence)
                  assert.equal(command.turnId, call.turnId)
                  assert.equal(command.cwd, participant.workspace)
                  assert.equal(command.status, 'running')
                  assert.equal(command.exitCode, null)
                  assert.equal(command.descendantStatus, 'unestablished')
                  assert.equal(command.sourceCommandMatches, true)
                  const endOfInterval = await participant.boundary.listManagedCommands(call.threadId, {
                    custodyId: scope.custodyId, afterCommandSequence: census.nextAfterCommandSequence,
                    throughCommandSequence: census.throughCommandSequence, limit: 1, expectedSourceCommand: COMMAND_SOURCE,
                  }, t.signal)
                  assert.deepEqual(endOfInterval.commands, [])
                  assert.equal(endOfInterval.throughCommandSequence, census.throughCommandSequence)
                  assert.equal(endOfInterval.nextAfterCommandSequence, census.throughCommandSequence)
                  assert.equal(endOfInterval.hasMore, false)
                  const operation = { operationId: 'managed-native-registration-source',
                    itemId: command.itemId, processId: command.processId,
                    custodyId: held.custodyId, expectedSourceCommand: COMMAND_SOURCE }
                  let source = await participant.boundary.controlManagedCommand(call.threadId, { ...operation, action: 'poll' })
                  await until(async () => {
                    if (source.state !== 'pending') return true
                    source = await participant.boundary.controlManagedCommand(call.threadId, { ...operation, action: 'readOperation' })
                    return source.state !== 'pending'
                  })
                  assert.equal(source.state, 'completed')
                  assert.equal(source.reason, null)
                  assert.equal(source.custodyId, held.custodyId)
                  assert.equal(source.result?.itemId, command.itemId)
                  assert.equal(source.result?.processId, command.processId)
                  assert.equal(source.result?.turnId, call.turnId)
                  assert.equal(source.result?.sourceCommandMatches, true)
                  assert.equal(source.result?.controlApplied, false)
                  assert.equal(source.result?.exited, false)
                  assert.equal(source.result?.snapshotMode, 'current')
                }
              } finally {
                const released = await participant.boundary.releaseManagedParticipant(call.threadId)
                assert.equal(released.held, false)
                assert.equal(released.custodyId, participant.identity!.custodyId)
              }
              participant.registrationAdmissionVerified = true
              if (commandProbe) {
                participant.commandSourceVerified = true
                // The callback keeps the actual command cell alive across the
                // steered exec yield and subsequent native wait until parking.
                await participant.commandProbeRelease.promise
              }
            } catch (error) {
              providerFailure ??= closedFailure('registration_admission', error)
              throw providerFailure
            }
          }
          return { success: true, contentItems: [{ type: 'inputText', text: `HOST_PROBE:${label}` }] }
        },
        onExecutionObservation(event) {
          if (event.source_facts) participant.nativeVersion = event.source_facts.codex_version
          // Generic receipt observations share the native method and identity,
          // but only semantic lifecycle projections carry a turn state.
          if (event.phase === 'received' && event.kind === 'lifecycle' && event.details.stage === 'turn_started' &&
              event.source_method === 'turn/started' && event.identity.turn_id) {
            participant.activeTurns.add(event.identity.turn_id)
          }
          if (event.phase === 'received' && event.kind === 'lifecycle' && event.details.stage === 'turn_completed' &&
              event.source_method === 'turn/completed' && event.identity.turn_id) {
            participant.completedTurns.add(event.identity.turn_id)
            participant.terminalTurns.push({ turnId: event.identity.turn_id, status: String(event.details.state) })
          }
          if (event.source_method === 'core/native_process/close' && !cleaning) {
            if (participant.expectedNativeCloses > 0) participant.expectedNativeCloses--
            else participant.nativeClosedBeforeCleanup = true
          }
        },
      }
      participant.boundaryOptions = options
      participant.boundary = new ObservedNativeBoundary(native, workspace, options)
      participant.request = {
        executionId: `native-fixture-${label}`, mode: boundedParticipant(label) ? 'turn' : 'goal',
        objective: `${marker}: exercise the exact fixture assignment until it is explicitly parked.`,
        developerInstructions: `${marker}. Credentialless native transport qualification only; no mathematical or production effect is requested. ${HISTORICAL_MODEL_POLICY}`,
        // These are the current exact hierarchy carriers, not old native role TOMLs.
        instructionHierarchy: { authorityRoot,
          targetPath: boundedParticipant(label) ? authorityRoot : path.join(authorityRoot, 'executive', label) },
        initialContextText: `${marker}: retained fixture context remains separate from instructions.`,
        dynamicTools: [{ type: 'function', name: PROBE_TOOL, description: 'Read this fixture participant binding.',
          inputSchema: { type: 'object', properties: { participant: { type: 'string', enum: [label] } },
            required: ['participant'], additionalProperties: false } }],
        ...(boundedParticipant(label) ? { initialInput: { deliveryId: `managed-native-${label}-input`,
          text: `${marker}: perform the bounded fixture probe and return its result.` } } : {}),
      }
      if (label === 'calculation' || label === 'successor') participant.request = { ...participant.request,
        dynamicTools: [...participant.request.dynamicTools!, { type: 'function', name: CALCULATION_TOOL,
          description: 'Launch the registered local arithmetic calculation.',
          inputSchema: { type: 'object', properties: { action: { type: 'string', enum: [label === 'successor' ? 'register' : 'launch'] }, plan: { type: 'object' } },
            required: ['action', 'plan'], additionalProperties: false } }] }
      participants.push(participant)
      return participant
    }
    const role1 = create('role1')
    const investigation = create('investigation')
    fs.writeFileSync(path.join(role1.workspace, 'command-probe.sh'), [
      '#!/bin/sh', 'set -eu',
      "trap 'printf terminated > command-terminated; exit 99' TERM INT",
      'printf started > command-started',
      'printf "MANAGED_NATIVE_COMMAND_STARTED\\n"',
      'iterations=0', 'while [ ! -f command-release ]; do',
      '  iterations=$((iterations + 1))',
      '  printf "%s\\n" "$iterations" > command-heartbeat',
      '  if [ "$iterations" -ge 1800 ]; then printf timeout > command-timeout; exit 98; fi',
      '  sleep 0.05', 'done',
      'printf completed > command-completed', 'printf "MANAGED_NATIVE_COMMAND_FINISHED\\n"', '',
    ].join('\n'), { flag: 'wx', mode: 0o700 })

    const start = async (participant: Participant): Promise<void> => {
      startupStep = `${participant.label}:request_start`
      const started = participant.boundary.startManagedParticipant(participant.request, t.signal)
      // Consume a startup rejection while waiting for the real identity callback.
      let startError: unknown
      void started.catch(error => { startError = error })
      startupStep = `${participant.label}:waiting_materialized_identity`
      await until(() => { if (startError) throw startError; return participant.identity !== null })
      startupStep = `${participant.label}:identity_bound_before_activation`
      assert.equal(participant.requests, 0)
      assert.equal(participant.boundary.methods.includes('turn/start'), false)
      assert.equal(participant.boundary.methods.includes('thread/goal/set'), false)
      startupStep = `${participant.label}:read_preactivation_state`
      const beforeActivation = await state(participant)
      startupStep = `${participant.label}:check_preactivation_state`
      assert.equal(beforeActivation.activeTurnId, null)
      assert.equal(beforeActivation.goal, null)
      assert.equal(safelyHeld(beforeActivation), true)
      startupStep = `${participant.label}:initial_command_scope`
      participant.commandScope = await participant.boundary.captureManagedCommandScope(participant.identity!.threadId)
      assert.equal(participant.commandScope.executionId, participant.identity!.executionId)
      assert.equal(participant.commandScope.custodyId, participant.identity!.custodyId)
      assert.equal(participant.commandScope.commandSequence, 0)
      assert.equal(beforeActivation.control!.commandSequence, 0)
      startupStep = `${participant.label}:release_binding_and_activate`
      participant.bindingRelease.release()
      const identity = await started
      startupStep = `${participant.label}:check_activated_identity`
      assert.equal(identity.threadId, participant.identity!.threadId)
      assert.equal(participant.nativeVersion, CLI_VERSION)
      startupStep = `${participant.label}:activation_complete`
    }
    phase = 'independent_roots'
    await start(role1)
    await start(investigation)
    assert.notEqual(role1.identity!.threadId, investigation.identity!.threadId)
    await until(() => role1.requests === 3 && investigation.requests === 3)
    role1.providerGate.release()
    await until(() => fs.existsSync(path.join(role1.workspace, 'command-started')))
    assert.equal(fs.readFileSync(path.join(role1.workspace, 'command-started'), 'utf8'), 'started')
    await heartbeatAdvances(role1)
    await until(() => role1.commandSourceVerified)
    await until(async () => (await state(role1)).commands.some(command => command.status === 'inProgress'))
    const before = await state(role1)
    assert.ok(before.activeTurnId)
    assert.equal(before.goal?.status, 'active')
    assert.equal((await state(investigation)).goal?.status, 'active')
    assert.ok(role1.activeTurns.size >= 2 && investigation.activeTurns.size >= 2)

    phase = 'active_tool_wait_input'
    const delivery = await role1.boundary.presentParticipantInput(role1.identity!.threadId, STEER)
    assert.equal(delivery.state, 'accepted')
    assert.equal(delivery.nativeTurnId, before.activeTurnId)
    assert.equal((await state(role1)).activeTurnId, before.activeTurnId)
    assert.equal(role1.boundary.methods.includes('turn/interrupt'), false)
    await heartbeatAdvances(role1)
    await until(async () => (await state(role1)).control!.admittedToolCalls.some(call =>
      call.handler === 'code_mode_wait' && call.callId === 'role1-command-wait' &&
      call.turnId === before.activeTurnId && call.cellId === role1.codeModeCellId))
    const role1RequestsBeforePark = role1.requests
    assert.equal(role1RequestsBeforePark, 4)

    phase = 'noninterrupting_retirement'
    const parked = await role1.boundary.parkManagedParticipant(role1.identity!.threadId, 'operator_stop')
    assert.equal(parked.state, 'retained_execution')
    assert.equal(parked.participant.goal?.status, 'paused')
    assert.equal(parked.participant.lifecycle, 'parking')
    const retirement = await role1.boundary.retireManagedParticipant(role1.identity!.threadId)
    assert.equal(retirement.state, 'retained_execution')
    assert.equal(retirement.stopResult, null)
    assert.equal(retirement.participant.lifecycle, 'retiring')
    assert.equal(retirement.participant.activeTurnId, before.activeTurnId)
    assert.ok(retirement.participant.commands.some(command => command.status === 'inProgress'))
    await heartbeatAdvances(role1)
    assert.equal(fs.existsSync(path.join(role1.workspace, 'command-terminated')), false)
    assert.equal(role1.boundary.methods.includes('turn/interrupt'), false)
    assert.equal(role1.boundary.methods.includes('thread/archive'), false)
    assert.equal(role1.nativeClosedBeforeCleanup, false)
    assert.equal((await role1.boundary.presentParticipantInput(role1.identity!.threadId, {
      deliveryId: 'managed-native-after-retirement', text: 'This later arrival must remain outside retiring execution.',
    })).state, 'unavailable')

    role1.commandProbeRelease.release()
    // The current code-mode call drains naturally; its running shell remains
    // owned. Subsequent inference must wait at the actual native held gate.
    await until(async () => {
      const current = await state(role1)
      return safelyHeld(current) && current.control!.waitingInference > 0
    })
    const held = await state(role1)
    assert.ok(held.control!.waitingInference > 0)
    assert.equal(role1.requests, role1RequestsBeforePark)
    await heartbeatAdvances(role1)
    const command = held.commands.find(item => item.status === 'inProgress' && typeof item.processId === 'string')
    assert.ok(command && command.processId)
    let operationSequence = 0
    const pollCommand = async (): Promise<ManagedParticipantCommandOutcome> => {
      const operation = { operationId: `managed-native-command-poll-${++operationSequence}`,
        itemId: command.itemId, processId: command.processId!, action: 'poll' as const }
      let outcome = await role1.boundary.controlManagedCommand(role1.identity!.threadId, operation)
      await until(async () => {
        if (outcome.state !== 'pending') return true
        outcome = await role1.boundary.controlManagedCommand(role1.identity!.threadId, { ...operation, action: 'readOperation' })
        return outcome.state !== 'pending'
      })
      assert.equal(outcome.state, 'completed')
      assert.equal(outcome.reason, null)
      assert.equal(outcome.executionId, role1.request.executionId)
      assert.equal(outcome.custodyId, role1.identity!.custodyId)
      assert.ok(outcome.result)
      assert.equal(outcome.result.itemId, command.itemId)
      assert.equal(outcome.result.processId, command.processId)
      assert.equal(outcome.result.turnId, before.activeTurnId)
      assert.equal(outcome.result.outputScope, 'retained_head_tail_snapshot')
      assert.equal(outcome.result.snapshotMode, 'current')
      assert.equal(outcome.result.controlApplied, false)
      assert.equal(outcome.result.sourceCommandMatches, null)
      assert.equal(outcome.result.error, null)
      return outcome
    }
    const liveCommand = await pollCommand()
    assert.equal(liveCommand.result!.exited, false)
    assert.equal(liveCommand.result!.descendantStatus, 'unestablished')
    assert.equal(liveCommand.result!.exitCode, null)
    assert.ok(liveCommand.result!.output.includes('MANAGED_NATIVE_COMMAND_STARTED'))

    phase = 'unaffected_goal_continuation'
    investigation.providerGate.release()
    await until(() => investigation.requests === 4)
    assert.ok(investigation.activeTurns.size >= 3)
    assert.equal((await state(investigation)).goal?.status, 'active')
    assert.equal((await state(role1)).goal?.status, 'paused')
    assert.equal((await state(role1)).activeTurnId, before.activeTurnId)
    await heartbeatAdvances(role1)
    assert.equal((await investigation.boundary.parkManagedParticipant(investigation.identity!.threadId, 'operator_stop')).state,
      'retained_execution')
    investigation.finalReplyGate.release()

    phase = 'original_command_collection'
    fs.writeFileSync(path.join(role1.workspace, 'command-release'), 'release the original fixture command\n', { flag: 'wx' })
    let terminalCommand = await pollCommand()
    await until(async () => {
      if (terminalCommand.result!.exited && terminalCommand.result!.descendantStatus === 'settled') return true
      terminalCommand = await pollCommand()
      return terminalCommand.result!.exited && terminalCommand.result!.descendantStatus === 'settled'
    })
    assert.equal(terminalCommand.result!.exitCode, 0)
    assert.equal(terminalCommand.result!.descendantStatus, 'settled')
    assert.ok(terminalCommand.result!.output.includes('MANAGED_NATIVE_COMMAND_STARTED'))
    assert.ok(terminalCommand.result!.output.includes('MANAGED_NATIVE_COMMAND_FINISHED'))
    assert.equal(terminalCommand.result!.omittedOutputBytes, 0)
    assert.equal(terminalCommand.result!.totalOutputBytes, Buffer.byteLength(terminalCommand.result!.output))
    const originalOutcome = await role1.boundary.controlManagedCommand(role1.identity!.threadId, {
      operationId: terminalCommand.operationId, itemId: command.itemId, processId: command.processId,
      action: 'readOperation',
    })
    assert.deepEqual(originalOutcome, terminalCommand)
    const refreshedPoll = await role1.boundary.controlManagedCommand(role1.identity!.threadId, {
      operationId: liveCommand.operationId, itemId: command.itemId, processId: command.processId,
      action: 'readOperation',
    })
    assert.equal(refreshedPoll.state, 'completed')
    assert.equal(refreshedPoll.operationId, liveCommand.operationId)
    assert.equal(refreshedPoll.custodyId, role1.identity!.custodyId)
    assert.equal(refreshedPoll.result!.snapshotMode, 'current')
    assert.deepEqual(refreshedPoll.result, terminalCommand.result)
    assert.equal((await state(role1)).commands.find(item => item.itemId === command.itemId)?.status, 'completed',
      'an earlier poll identity must read current terminal command custody')
    assert.equal((await state(role1)).commands.find(item => item.itemId === command.itemId)?.descendantStatus, 'settled')
    const terminalCensus = await role1.boundary.listManagedCommands(role1.identity!.threadId, {
      custodyId: role1.identity!.custodyId, afterCommandSequence: role1.commandScope!.commandSequence,
      throughCommandSequence: role1.commandScope!.commandSequence + 1, limit: 1, expectedSourceCommand: COMMAND_SOURCE,
    }, t.signal)
    assert.equal(terminalCensus.commands.length, 1)
    assert.equal(terminalCensus.commands[0]!.itemId, command.itemId)
    assert.equal(terminalCensus.commands[0]!.processId, command.processId)
    assert.equal(terminalCensus.commands[0]!.turnId, command.turnId)
    assert.equal(terminalCensus.commands[0]!.status, 'completed')
    assert.equal(terminalCensus.commands[0]!.exitCode, 0)
    assert.equal(terminalCensus.commands[0]!.descendantStatus, 'settled')
    assert.equal(terminalCensus.commands[0]!.sourceCommandMatches, true)
    await until(async () => safelyHeld(await state(role1)) && safelyHeld(await state(investigation)))
    assert.equal(fs.readFileSync(path.join(role1.workspace, 'command-completed'), 'utf8'), 'completed')
    assert.equal(fs.existsSync(path.join(role1.workspace, 'command-terminated')), false)
    assert.equal(fs.existsSync(path.join(role1.workspace, 'command-timeout')), false)
    assert.equal(role1.requests, role1RequestsBeforePark, 'command collection must not resume held cognition')
    const nativeRows = await pages(role1)
    const inputs = nativeRows.filter(({ item }) => item.type === 'userMessage' && item.clientId === STEER.deliveryId)
    assert.equal(inputs.length, 1)
    assert.equal(inputs[0]!.turnId, before.activeTurnId)
    assert.equal(object((inputs[0]!.item.content as unknown[])[0]).text, STEER.text)
    assert.equal(typeof inputs[0]!.item.id, 'string')
    const commandRows = nativeRows.filter(({ item }) => item.type === 'commandExecution')
    assert.ok(commandRows.some(({ item, turnId }) => item.status === 'completed' && item.exitCode === 0 && turnId === before.activeTurnId))
    let reconciled = await role1.boundary.reconcileParticipantInput(role1.identity!.threadId, STEER.deliveryId)
    const reconciliationCursors = new Set<string>()
    while (reconciled.result.nativeInputId === null && reconciled.nextCursor !== null) {
      t.signal.throwIfAborted()
      assert.ok(reconciliationCursors.size < 256 && !reconciliationCursors.has(reconciled.nextCursor))
      reconciliationCursors.add(reconciled.nextCursor)
      reconciled = await role1.boundary.reconcileParticipantInput(role1.identity!.threadId, STEER.deliveryId, reconciled.nextCursor)
    }
    assert.equal(reconciled.result.state, 'accepted')
    assert.equal(reconciled.result.nativeInputId, inputs[0]!.item.id)
    // The original turn remains unfinished, but actual inference/tools/cells,
    // owner calls and descendants are drained under the native hold. Retirement
    // can preserve its history without manufacturing turn completion or sending
    // an interrupt solely to clear the active-turn identifier.
    phase = 'drained_held_retirement_after_collection'
    const closed = await role1.boundary.retireManagedParticipant(role1.identity!.threadId)
    assert.equal(closed.state, 'retired')
    assert.equal(closed.stopResult, null)
    assert.equal(closed.participant.activeTurnId, before.activeTurnId)
    assert.equal(role1.boundary.methods.includes('turn/interrupt'), false)
    assert.equal(closed.participant.commands.find(item => item.itemId === command.itemId)?.descendantStatus, 'settled')
    assert.equal(fs.existsSync(path.join(role1.workspace, 'command-terminated')), false)
    const afterCloseOutcome = await role1.boundary.controlManagedCommand(role1.identity!.threadId, {
      operationId: terminalCommand.operationId, itemId: command.itemId, processId: command.processId,
      action: 'readOperation',
    })
    assert.deepEqual(afterCloseOutcome, terminalCommand)
    assert.equal((await investigation.boundary.parkManagedParticipant(investigation.identity!.threadId, 'operator_stop')).state, 'parked')
    phase = 'parked_same_thread_recovery'
    const originalIdentity = structuredClone(investigation.identity!)
    const beforePhysicalClose = await state(investigation)
    assert.equal(beforePhysicalClose.goal?.status, 'paused')
    assert.equal(safelyHeld(beforePhysicalClose), true)
    assert.equal(beforePhysicalClose.commandCoverage, 'connection_lifetime')
    assert.deepEqual(beforePhysicalClose.commands, [])
    const originalGoal = structuredClone(beforePhysicalClose.goal)
    const originalRequestBytes = JSON.stringify(investigation.request)
    const originalHistory = await pages(investigation)
    assert.ok(originalHistory.length > 0)
    await investigation.boundary.assertRetainedUnarchived(originalIdentity.threadId)
    const originalBoundary = investigation.boundary
    const closeMethods = originalBoundary.methods.length
    const requestsBeforeClose = investigation.requests
    assert.equal(investigation.nativeClosedBeforeCleanup, false)
    investigation.expectedNativeCloses++
    await originalBoundary.stop()
    assert.equal(originalBoundary.isReady(), false)
    await until(() => investigation.expectedNativeCloses === 0)
    assert.equal(originalBoundary.methods.slice(closeMethods).some(method =>
      ['thread/goal/set', 'thread/goal/clear', 'thread/archive', 'turn/interrupt'].includes(method)), false,
    'physical closure must not manufacture a completed Goal or archive its thread')
    // This proof is derived only after actual successful physical closure of
    // the exact prior Session, with its final native registration cut. Recovery
    // starts with partial historical command coverage until that proof is used.
    const closedCustody: ManagedParticipantClosedCustody = {
      custodyId: beforePhysicalClose.control!.custodyId,
      executionId: originalIdentity.executionId,
      nativeThreadId: originalIdentity.threadId,
      closedAt: new Date().toISOString(),
      finalCommandSequence: beforePhysicalClose.control!.commandSequence,
      commands: beforePhysicalClose.commands,
    }
    investigation.bindingRelease = gate()
    const effectiveRequest = effectiveParticipantModelRequest(investigation.request, {
      expectedModelProvider: 'openai', expectedModel: CONTINUATION_MODEL, reasoningEffort: 'ultra',
    }) as ManagedParticipantRequest
    assert.notEqual(effectiveRequest, investigation.request)
    assert.equal(JSON.stringify(investigation.request), originalRequestBytes)
    assert.equal(effectiveRequest.developerInstructions.startsWith(investigation.request.developerInstructions), true)
    const developerClarification = effectiveRequest.developerInstructions
      .slice(investigation.request.developerInstructions.length).trim()
    assert.ok(developerClarification.includes(CONTINUATION_MODEL))
    assert.ok(developerClarification.includes('openai'))
    assert.ok(developerClarification.includes('ultra'))
    assert.deepEqual({ ...effectiveRequest, developerInstructions: investigation.request.developerInstructions }, investigation.request)
    investigation.expectedModel = CONTINUATION_MODEL
    const continuationOptions: CodexAppServerBoundaryOptions = { ...investigation.boundaryOptions,
      goalPolicy: { ...investigation.boundaryOptions.goalPolicy!, expectedModel: CONTINUATION_MODEL,
        modelCatalogPath: continuationCatalog,
        readOnlyRoots: [...investigation.boundaryOptions.goalPolicy!.readOnlyRoots!, continuationCatalogRoot] } }
    assert.ok(continuationOptions.goalPolicy?.readOnlyRoots)
    const effectiveDeveloperInstructions = resolveGoalEpochInstructions(effectiveRequest,
      continuationOptions.goalPolicy.readOnlyRoots).developerInstructions
    const selectedRuntimePolicy = { expectedModelProvider: 'openai', expectedModel: CONTINUATION_MODEL,
      reasoningEffort: 'ultra', helperReasoningEffort: 'ultra', policyRevision: 'fixture-policy-model-switch', allowInternalHelpers: true,
      developerInstructions: effectiveDeveloperInstructions }
    investigation.modelContinuation = { originalRequestBytes, developerClarification, payloadVerified: false,
      runtimePolicyText: participantRuntimePolicyText(selectedRuntimePolicy) }
    investigation.boundary = new ObservedNativeBoundary(native, investigation.workspace, continuationOptions)
    const recovered = investigation.boundary.recoverManagedParticipant(originalIdentity.threadId, effectiveRequest, t.signal)
    let recoveryError: unknown
    void recovered.catch(error => { recoveryError = error })
    await until(() => {
      if (recoveryError) throw recoveryError
      return investigation.identity?.activation === 'recover'
    })
    assert.equal(investigation.identity!.threadId, originalIdentity.threadId)
    assert.equal(investigation.identity!.executionId, originalIdentity.executionId)
    assert.notEqual(investigation.identity!.custodyId, originalIdentity.custodyId)
    assert.equal(investigation.boundary.bindingFinished, false)
    const bindingHeld = await state(investigation)
    assert.equal(safelyHeld(bindingHeld), true)
    assert.equal(bindingHeld.commandCoverage, 'recovered_partial')
    assert.deepEqual(bindingHeld.goal, originalGoal)
    assert.equal(investigation.requests, requestsBeforeClose)
    assert.equal(investigation.boundary.methods.some(method =>
      ['thread/start', 'thread/inject_items', 'turn/start', 'thread/goal/set'].includes(method)), false)
    assert.equal(investigation.boundary.controlActions.includes('release'), false)
    investigation.boundary.restoreClosedManagedCustody(originalIdentity.threadId, [closedCustody], originalIdentity.custodyId)
    investigation.bindingRelease.release()
    const recoveredHeld = await recovered
    assert.equal(recoveredHeld.threadId, originalIdentity.threadId)
    assert.equal(recoveredHeld.commandCoverage, 'closed_custody')
    assert.equal(safelyHeld(recoveredHeld), true)
    assert.deepEqual(recoveredHeld.goal, originalGoal)
    assert.deepEqual(await pages(investigation), originalHistory)
    await investigation.boundary.assertRetainedUnarchived(originalIdentity.threadId)
    assert.equal(investigation.requests, requestsBeforeClose, 'held recovery must not admit inference')
    assert.equal(investigation.boundary.methods.filter(method => method === 'thread/resume').length, 1)
    assert.deepEqual(investigation.boundary.resumes, [{ model: CONTINUATION_MODEL,
      modelProvider: 'openai', developerInstructions: effectiveDeveloperInstructions }])
    assert.equal(JSON.stringify(investigation.request), originalRequestBytes)
    assert.equal(investigation.boundary.methods.some(method =>
      ['thread/start', 'thread/inject_items', 'turn/start', 'thread/goal/set'].includes(method)), false)
    assert.equal(investigation.boundary.controlActions.includes('release'), false)
    t.diagnostic('Real native parked investigation survived physical AppServer closure; a fresh boundary recovered the same unarchived thread, unchanged Goal, saved request and original history under held admission with a distinct synthetic same-provider model and current developer policy, actual prior Session closure proof and no initial-context replay or inference.')

    phase = 'canonical_held_owner_input'
    const inputMethods = investigation.boundary.methods.length
    const inputReleases = investigation.boundary.controlActions.filter(action => action === 'release').length
    const inputRequests = investigation.requests
    const heldBeforeInput = await state(investigation)
    const preparedInputs: ManagedParticipantInputLocator[] = []
    const preparedPath = path.join(root, 'held-input-prepared.json')
    const acceptedInput = await investigation.boundary.presentParticipantInput(investigation.identity!.threadId, HELD_INPUT, {
      onPrepared: async locator => {
        assert.equal(locator.custodyId, investigation.identity!.custodyId)
        const descriptor = fs.openSync(preparedPath, 'wx', 0o600)
        try { fs.writeFileSync(descriptor, JSON.stringify({ text: HELD_INPUT.text, locator })); fs.fsyncSync(descriptor) }
        finally { fs.closeSync(descriptor) }
        const directory = fs.openSync(path.dirname(preparedPath), 'r')
        try { fs.fsyncSync(directory) } finally { fs.closeSync(directory) }
        preparedInputs.push(locator)
      },
    })
    assert.equal(preparedInputs.length, 1)
    const durableInput = JSON.parse(fs.readFileSync(preparedPath, 'utf8')) as { text: string; locator: ManagedParticipantInputLocator }
    assert.deepEqual(durableInput, { text: HELD_INPUT.text, locator: preparedInputs[0]! })
    assert.equal(acceptedInput.state, 'accepted')
    assert.equal(acceptedInput.nativeTurnId, null)
    assert.equal(acceptedInput.nativeInputId, durableInput.locator.nativeItemId)
    assert.equal(investigation.requests, inputRequests)
    const heldAfterInput = await state(investigation)
    assert.equal(safelyHeld(heldAfterInput), true)
    assert.equal(heldAfterInput.activeTurnId, heldBeforeInput.activeTurnId)
    assert.equal(investigation.boundary.methods.slice(inputMethods).some(method =>
      ['turn/start', 'turn/steer', 'turn/interrupt', 'thread/inject_items'].includes(method)), false)
    let heldInputRead = await investigation.boundary.reconcileParticipantInput(investigation.identity!.threadId,
      HELD_INPUT.deliveryId, null, durableInput)
    const heldInputCursors = new Set<string>()
    while (heldInputRead.nextCursor !== null) {
      t.signal.throwIfAborted()
      assert.equal(heldInputCursors.has(heldInputRead.nextCursor), false)
      heldInputCursors.add(heldInputRead.nextCursor)
      heldInputRead = await investigation.boundary.reconcileParticipantInput(investigation.identity!.threadId,
        HELD_INPUT.deliveryId, heldInputRead.nextCursor, durableInput)
    }
    assert.equal(heldInputRead.result.state, 'accepted')
    assert.equal(heldInputRead.result.nativeInputId, acceptedInput.nativeInputId)
    assert.equal(investigation.requests, inputRequests, 'canonical reconciliation admitted cognition')
    assert.equal(investigation.boundary.controlActions.filter(action => action === 'release').length, inputReleases,
      'canonical owner input temporarily released cognition admission')
    const runtimePolicyBinding = { participantId: 'fixture-investigation', executionId: originalIdentity.executionId,
      nativeThreadId: originalIdentity.threadId }
    await deliverParticipantRuntimePolicy({ boundary: investigation.boundary, operations: runtimePolicyOperations,
      binding: runtimePolicyBinding, policy: selectedRuntimePolicy })
    assert.equal(investigation.requests, inputRequests, 'developer policy delivery admitted inference while held')
    await investigation.boundary.resumeManagedParticipant(investigation.identity!.threadId, effectiveRequest, t.signal)
    await until(async () => investigation.requests === 5 && safelyHeld(await state(investigation)))
    assert.equal(investigation.modelContinuation.payloadVerified, true)
    assert.ok(investigation.boundary.resumedReasoningEfforts.length > 0)
    assert.equal(investigation.boundary.resumedReasoningEfforts.every(effort => effort === 'ultra'), true)
    assert.equal(JSON.stringify(investigation.request), originalRequestBytes)
    assert.equal(investigation.boundary.resumes.every(resume => resume.model === CONTINUATION_MODEL &&
      resume.modelProvider === 'openai' && resume.developerInstructions === effectiveDeveloperInstructions), true)
    const continuationClosedCustodies: ManagedParticipantClosedCustody[] = [closedCustody]
    const mixedRuntimePolicy = { ...selectedRuntimePolicy, helperReasoningEffort: 'max', policyRevision: 'fixture-policy-helper-only' }
    for (const nextSequence of [6, 7]) {
      phase = nextSequence === 6 ? 'same_model_helper_policy_change' : 'cold_runtime_policy_reconciliation'
      assert.equal((await investigation.boundary.parkManagedParticipant(investigation.identity!.threadId, 'operator_stop')).state, 'parked')
      const priorIdentity = structuredClone(investigation.identity!)
      const priorState = await state(investigation)
      assert.equal(safelyHeld(priorState), true)
      assert.equal(priorState.goal!.status, 'paused')
      const priorHistory = await pages(investigation)
      investigation.expectedNativeCloses++
      await investigation.boundary.stop()
      await until(() => investigation.expectedNativeCloses === 0)
      continuationClosedCustodies.push({ custodyId: priorIdentity.custodyId, executionId: priorIdentity.executionId,
        nativeThreadId: priorIdentity.threadId, closedAt: new Date().toISOString(),
        finalCommandSequence: priorState.control!.commandSequence, commands: priorState.commands })
      const mixedRequest = effectiveParticipantModelRequest(investigation.request, mixedRuntimePolicy) as ManagedParticipantRequest
      const mixedOptions: CodexAppServerBoundaryOptions = { ...continuationOptions,
        goalPolicy: { ...continuationOptions.goalPolicy!, organicHelperReasoningEffort: 'max' } }
      const effectiveMixedPolicy = { ...mixedRuntimePolicy, developerInstructions: resolveGoalEpochInstructions(mixedRequest,
        mixedOptions.goalPolicy!.readOnlyRoots!).developerInstructions }
      investigation.bindingRelease = gate()
      investigation.modelContinuation = { originalRequestBytes,
        developerClarification: mixedRequest.developerInstructions.slice(investigation.request.developerInstructions.length).trim(),
        payloadVerified: false, runtimePolicyText: participantRuntimePolicyText(effectiveMixedPolicy) }
      investigation.boundary = new ObservedNativeBoundary(native, investigation.workspace, mixedOptions)
      const pendingRecovery = investigation.boundary.recoverManagedParticipant(priorIdentity.threadId, mixedRequest, t.signal)
      let pendingRecoveryError: unknown
      void pendingRecovery.catch(error => { pendingRecoveryError = error })
      await until(() => {
        if (pendingRecoveryError) throw pendingRecoveryError
        return investigation.identity!.custodyId !== priorIdentity.custodyId
      })
      investigation.boundary.restoreClosedManagedCustody(priorIdentity.threadId, continuationClosedCustodies, priorIdentity.custodyId)
      investigation.bindingRelease.release()
      const held = await pendingRecovery
      assert.equal(safelyHeld(held), true)
      assert.equal(investigation.requests, nextSequence - 1)
      assert.deepEqual(await pages(investigation), priorHistory)
      const policyMethods = investigation.boundary.methods.length
      await deliverParticipantRuntimePolicy({ boundary: investigation.boundary, operations: runtimePolicyOperations,
        binding: runtimePolicyBinding, policy: effectiveMixedPolicy })
      assert.equal(investigation.requests, nextSequence - 1)
      assert.equal(investigation.boundary.methods.slice(policyMethods).some(method => ['turn/start', 'turn/steer'].includes(method)), false)
      assert.equal(investigation.boundary.controlActions.includes('release'), false)
      await investigation.boundary.resumeManagedParticipant(priorIdentity.threadId, mixedRequest, t.signal)
      await until(async () => investigation.requests === nextSequence && safelyHeld(await state(investigation)))
      assert.equal(investigation.modelContinuation.payloadVerified, true)
      assert.equal(JSON.stringify(investigation.request), originalRequestBytes)
    }
    assert.equal((await investigation.boundary.parkManagedParticipant(investigation.identity!.threadId, 'operator_stop')).state, 'parked')
    assert.equal((await investigation.boundary.retireManagedParticipant(investigation.identity!.threadId)).state, 'retired')
    assert.equal(investigation.boundary.methods.includes('thread/inject_items'), false,
      'continuation after held recovery must not replay the original initial context')
    assert.deepEqual((await pages(investigation)).slice(0, originalHistory.length), originalHistory)
    assert.equal(fs.readFileSync(catalog).equals(catalogBytes), true, 'fixture changed the original pinned model catalog')
    await investigation.boundary.assertRetainedUnarchived(originalIdentity.threadId)
    t.diagnostic('The first resumed loopback payload selected the synthetic model with catalog-mapped xhigh for Ultra. Its retained developer prefix carried the original model instructions, followed by a native developer update naming the new model and delivering its complete changed instructions. The Host current runtime policy was delivered as an exact developer message before release. A subsequent helper-only Ultra-to-Max selection kept the same synthetic model, and another cold resume reconciled the original developer-policy locator without duplicate delivery; both first resumed provider payloads carried the current pair at developer authority. Original request bytes, history prefix, thread/execution identity and paused-to-held custody were retained. This is loopback protocol evidence.')

    phase = 'bounded_helper'
    const helper = create('helper')
    await start(helper)
    await until(() => helper.codeModeCellId !== null)
    const yielded = await state(helper)
    const originalCell = yielded.control!.unresolvedCodeModeExecutions.find(cell =>
      cell.callId === CELL_CALL && cell.cellId === helper.codeModeCellId)
    assert.ok(originalCell && originalCell.cellId)
    assert.equal(originalCell.turnId, yielded.activeTurnId)
    assert.equal(yielded.control!.admittedTools, 0, 'the execute wrapper must have ended before the custody check')
    assert.deepEqual(yielded.control!.admittedToolCalls, [])
    assert.deepEqual(yielded.commands, [], 'native command custody must not mask a pure runtime cell')
    await helper.boundary.holdManagedParticipant(helper.identity!.threadId)
    helper.finalReplyGate.release()
    await until(async () => {
      const current = await state(helper)
      return current.activeTurnId === null && current.control!.activeInference === 0 && current.control!.admittedTools === 0
    })
    const assertCellCustody = (current: ManagedParticipantState): void => {
      assert.equal(current.control!.held, true)
      assert.equal(current.activeTurnId, null)
      assert.equal(current.control!.admittedTools, 0)
      assert.deepEqual(current.control!.admittedToolCalls, [])
      assert.equal(current.control!.activeInference, 0)
      assert.equal(current.control!.activeOwnerOperations, 0)
      assert.equal(current.pendingOwnerOperations, 0)
      assert.deepEqual(current.uncertainInputs, [])
      assert.deepEqual(current.commands, [])
      assert.deepEqual(current.control!.unresolvedCodeModeExecutions, [originalCell])
    }
    phase = 'yielded_cell_custody_after_turn_completion'
    const parkedCell = await helper.boundary.parkManagedParticipant(helper.identity!.threadId, 'operator_stop')
    assert.equal(parkedCell.state, 'retained_execution')
    assertCellCustody(parkedCell.participant)
    const retiringCell = await helper.boundary.retireManagedParticipant(helper.identity!.threadId)
    assert.equal(retiringCell.state, 'retained_execution')
    assertCellCustody(retiringCell.participant)
    assert.equal(helper.boundary.methods.includes('turn/interrupt'), false)
    assert.equal(helper.nativeClosedBeforeCleanup, false)

    phase = 'original_yielded_cell_collection_while_retiring'
    const cellSelector = { custodyId: helper.identity!.custodyId, turnId: originalCell.turnId,
      callId: originalCell.callId, cellId: originalCell.cellId }
    let cellOperationSequence = 0
    let cellOutput = helper.codeModeInitialOutput
    // Each native wait consumes a chunk. Retain every actual receipt before
    // acknowledging it; a partial acknowledgement does not settle the cell.
    // No model history, instructions, auth material or custody token is saved.
    const receiptPath = path.join(root!, 'helper-original-code-mode-results.jsonl')
    const receiptHeader = { executionId: helper.identity!.executionId, turnId: originalCell.turnId,
      callId: originalCell.callId, cellId: originalCell.cellId, initialOutput: helper.codeModeInitialOutput }
    const retainedCellReceipts: unknown[] = [receiptHeader]
    const initialReceiptFd = fs.openSync(receiptPath, 'wx', 0o600)
    try { fs.writeFileSync(initialReceiptFd, JSON.stringify(receiptHeader) + '\n'); fs.fsyncSync(initialReceiptFd) }
    finally { fs.closeSync(initialReceiptFd) }
    const directoryFd = fs.openSync(root!, 'r')
    try { fs.fsyncSync(directoryFd) } finally { fs.closeSync(directoryFd) }
    const retainAndAcknowledgeCell = async (outcome: ManagedParticipantCodeModeOutcome): Promise<void> => {
      assert.ok(outcome.result)
      const receipt = { operationId: outcome.operationId, result: outcome.result }
      const receiptFd = fs.openSync(receiptPath, 'a')
      try { fs.writeFileSync(receiptFd, JSON.stringify(receipt) + '\n'); fs.fsyncSync(receiptFd) }
      finally { fs.closeSync(receiptFd) }
      retainedCellReceipts.push(receipt)
      const acknowledged = await helper.boundary.controlManagedCodeMode(helper.identity!.threadId, {
        ...cellSelector, operationId: outcome.operationId, action: 'acknowledge',
      })
      assert.equal(acknowledged.state, 'completed')
      assert.equal(acknowledged.reason, null)
      assert.equal(acknowledged.custodyId, cellSelector.custodyId)
      assert.equal(acknowledged.operationId, outcome.operationId)
      assert.deepEqual(acknowledged.result, { ...outcome.result, acknowledged: true })
    }
    const pollCell = async () => {
      const operation = { ...cellSelector, operationId: `managed-native-cell-poll-${++cellOperationSequence}` }
      let outcome = await helper.boundary.controlManagedCodeMode(helper.identity!.threadId, { ...operation, action: 'poll' })
      await until(async () => {
        if (outcome.state !== 'pending') return true
        outcome = await helper.boundary.controlManagedCodeMode(helper.identity!.threadId, { ...operation, action: 'readOperation' })
        return outcome.state !== 'pending'
      })
      assert.equal(outcome.state, 'completed')
      assert.equal(outcome.reason, null)
      assert.equal(outcome.executionId, helper.identity!.executionId)
      assert.equal(outcome.custodyId, cellSelector.custodyId)
      assert.equal(outcome.operationId, operation.operationId)
      assert.ok(outcome.result)
      assert.equal(outcome.result.turnId, cellSelector.turnId)
      assert.equal(outcome.result.callId, cellSelector.callId)
      assert.equal(outcome.result.cellId, cellSelector.cellId)
      assert.equal(outcome.result.source, 'live')
      assert.equal(outcome.result.acknowledged, false)
      const response = outcome.result.runtimeResponse
      const kinds = Object.keys(response)
      assert.equal(kinds.length, 1)
      const kind = kinds[0]!
      assert.ok(kind === 'Yielded' || kind === 'Result')
      assert.equal(outcome.result.terminal, kind === 'Result')
      const payload = object(response[kind])
      assert.equal(payload.cell_id, cellSelector.cellId)
      assert.ok(Array.isArray(payload.content_items))
      for (const item of payload.content_items) {
        assert.equal(item.type, 'input_text')
        assert.equal(typeof item.text, 'string')
        cellOutput += '\n' + item.text
      }
      if (kind === 'Result') assert.equal(payload.error_text, null)
      return outcome
    }
    let collectedCell = await pollCell()
    await until(async () => {
      if (collectedCell.result!.terminal) return true
      await retainAndAcknowledgeCell(collectedCell)
      assertCellCustody(await state(helper))
      collectedCell = await pollCell()
      return collectedCell.result!.terminal
    })
    assert.ok(cellOutput.includes(CELL_STARTED))
    const completion = cellOutput.split('\n').find(line => line.startsWith(CELL_FINISHED))
    assert.ok(completion)
    assert.deepEqual(JSON.parse(completion.slice(CELL_FINISHED.length)), { checksum: 500500 })
    const replayedCell = await helper.boundary.controlManagedCodeMode(helper.identity!.threadId, {
      ...cellSelector, operationId: collectedCell.operationId, action: 'readOperation',
    })
    assert.deepEqual(replayedCell, collectedCell, 'terminal polling must retain the original result without another destructive wait')
    const unacknowledgedCell = await helper.boundary.retireManagedParticipant(helper.identity!.threadId)
    assert.equal(unacknowledgedCell.state, 'retained_execution')
    assertCellCustody(unacknowledgedCell.participant)

    await retainAndAcknowledgeCell(collectedCell)
    assert.deepEqual(fs.readFileSync(receiptPath, 'utf8').trim().split('\n').map(line => JSON.parse(line)), retainedCellReceipts)
    assert.equal(safelyHeld(await state(helper)), true)
    assert.equal(helper.requests, 3, 'original cell collection must not resume cognition or start another script')
    assert.equal((await state(helper)).goal, null)
    assert.equal(helper.boundary.methods.includes('thread/goal/set'), false)
    const helperRows = await pages(helper)
    assert.equal(helperRows.filter(({ item }) => item.type === 'userMessage' && item.clientId === 'managed-native-helper-input').length, 1)
    assert.equal((await helper.boundary.retireManagedParticipant(helper.identity!.threadId)).state, 'retired')
    // Fixture identities and projected states only; no model, instruction or
    // tool payloads. Preserve the exact turn attribution before an assertion.
    t.diagnostic(JSON.stringify({ phase, participants: participants.map(participant => ({
      participant: participant.label, startedTurnIds: [...participant.activeTurns], terminalTurns: participant.terminalTurns,
    })) }))
    for (const participant of participants) {
      assert.equal(participant.nativeClosedBeforeCleanup, false)
      assert.equal(participant.boundary.methods.filter(method => method === 'turn/interrupt').length, 0)
      assert.equal(participant.boundary.methods.includes('thread/archive'), false)
      assert.equal(participant.probeCalls, participant.label === 'role1' ? 2 : 1)
      assert.ok(participant.completedTurns.size >= 1)
      assert.ok(participant.terminalTurns.every(({ status }) => status === 'completed' ||
        (participant.label === 'role1' && status === 'interrupted')))
    }
    assert.equal(fs.existsSync(path.join(codexHome, 'auth.json')), false)
    // A readback after the independent helper finishes bounds the absence of
    // further retired-Goal continuation; merely receiving pause is insufficient.
    assert.equal(safelyHeld(await state(role1)), true)
    assert.equal(safelyHeld(await state(investigation)), true)
    assert.equal(role1.requests, role1RequestsBeforePark)
    assert.equal(investigation.requests, 7)
    phase = 'native_saved_calculation_delivery'
    // Exercise the real Host calculation owner at its native process/file boundary.
    // Optional installed Core composition replaces permission callbacks only.
    // Fixed-program support remains an explicit fixture witness, not production
    // scientific/source admission or a full Host process qualification.
    // Dynamic import keeps the production Core-thread package independent of Host.
    const calculationModule = await import(pathToFileURL(path.join(repo,
      'systems/workstation_control/services/rh-mission-host/dist/participant-calculations.js')).href)
    coreFixture = await prepareNativeCoreFixture({ repo, root: root!, native, codexHome })
    const program = `exec /usr/bin/python3 - <<'RH_NATIVE_SAVED_WORK'
import hashlib,json,os,pathlib,signal,time
p=json.loads(os.environ['RH_CALCULATION_STATE'])
with (pathlib.Path.cwd()/'calculation-starts.jsonl').open('a') as starts:
    starts.write(json.dumps({'calculationId':p['calculationId'],'pid':os.getpid()})+'\\n')
n=0
accumulator=0
stopping=False
def hash_bytes(data): return 'sha256:'+hashlib.sha256(data).hexdigest()
def durable(filename,data):
    target=pathlib.Path(filename)
    temporary=target.with_name(target.name+'.partial')
    with temporary.open('xb') as stream:
        stream.write(data);stream.flush();os.fsync(stream.fileno())
    os.replace(temporary,target)
    directory=os.open(target.parent,os.O_RDONLY)
    try: os.fsync(directory)
    finally: os.close(directory)
def stop(_signal,_frame):
    global stopping
    stopping=True
signal.signal(signal.SIGINT,stop)
if p['resumeFrom'] is not None:
    original=p['resumeFrom']['files'][0]
    local=next(item for item in p['resumeMaterials']['files'] if item['sourcePath']==original['path'])
    assert local['path']!=original['path']
    assert pathlib.Path(local['path']).parent==pathlib.Path.cwd()
    data=pathlib.Path(local['path']).read_bytes()
    assert len(data)==original['size'] and hash_bytes(data)==original['identity']
    saved=json.loads(data)
    assert saved['source']==p['sourceIdentity'] and saved['total']==p['parameters']['total']
    assert saved['n']==p['resumeFrom']['progress']['completed']
    n=saved['n'];accumulator=saved['sum']
    with open(p['progress']['reference'],'a') as stream: stream.write('resumed-through:'+str(n)+'\\n')
while n<p['parameters']['total'] and not stopping:
    accumulator+=n;n+=1
    with open(p['progress']['reference'],'a') as stream: stream.write(str(n)+'\\n');stream.flush()
    time.sleep(0.01)
disposition='saved' if stopping and n<p['parameters']['total'] else 'completed'
exit_code=75 if disposition=='saved' else 0
filename=str(pathlib.Path(p['stateReceiptPath']).parent/(p['runToken']+'.state.json'))
data=json.dumps({'source':p['sourceIdentity'],'total':p['parameters']['total'],'n':n,'sum':accumulator},sort_keys=True).encode()
durable(filename,data)
receipt={'schemaVersion':'workstation_control.rh_calculation_state.v1','calculationId':p['calculationId'],
 'runToken':p['runToken'],'sourceIdentity':p['sourceIdentity'],'parameters':p['parameters'],'inputs':p['inputs'],
 'revision':1,'disposition':disposition,'exitCode':exit_code,'progress':{'completed':n,'total':p['parameters']['total']},
 'files':[{'path':filename,'size':len(data),'identity':hash_bytes(data)}],
 'continuation':'Continue the next counter and accumulator' if disposition=='saved' else None,
 'resumedFrom':p['resumeFrom'],'resumedMaterials':p['resumeMaterials']}
durable(p['stateReceiptPath'],json.dumps(receipt,sort_keys=True).encode())
print('NATIVE_SAVED_WORK:'+json.dumps({'n':n,'sum':accumulator,'disposition':disposition}),flush=True)
raise SystemExit(exit_code)
RH_NATIVE_SAVED_WORK
`
    const programIdentity = 'sha256:' + createHash('sha256').update(program).digest('hex')
    const originalCalculation = create('calculation')
    const successor = create('successor')
    const binding = (participant: Participant): { participantId: string; executionId: string; nativeThreadId: string } => {
      assert.ok(participant.identity)
      return { participantId: `participant-${participant.label}`, executionId: participant.identity.executionId,
        nativeThreadId: participant.identity.threadId }
    }
    const participantFor = (caller: WireObject): Participant => {
      const participant = participants.find(value => value.identity?.executionId === caller.executionId)
      assert.ok(participant)
      for (const [key, value] of Object.entries(binding(participant))) assert.equal(caller[key], value)
      return participant
    }
    const calculationStore = new calculationModule.ParticipantCalculations({
      directory: path.join(root!, 'calculation-custody'), missionId: coreFixture?.facts.mission_id ?? 'native-saved-work-fixture', owners: {
        async authorizeRegistration(caller: WireObject, action: string) {
          const exact = binding(participantFor(caller))
          await coreFixture?.authorize(exact, exact, action)
        },
        async readPlanSupport(_caller: WireObject, plan: WireObject) {
          assert.equal(plan.source.identity, programIdentity)
          assert.equal(plan.command, calculationModule.calculationInlineCommand(program, plan))
          return { state: 'supported', planDigest: calculationModule.calculationPlanDigest(plan),
            evidence: { source: 'bounded-native-fixture-program', scope: 'Fixture authority/support callback; actual stopping, receipt, delivery and resumption are exercised below.' } }
        },
        workspaceRoot(caller: WireObject) { return participantFor(caller).workspace },
        async captureLaunchScope(caller: WireObject) {
          const participant = participantFor(caller)
          const scope = await participant.boundary.captureManagedCommandScope(caller.nativeThreadId)
          return { custodyId: scope.custodyId, afterCommandSequence: scope.commandSequence }
        },
        async findOriginal(caller: WireObject, plan: WireObject, scope: WireObject) {
          const participant = participantFor(caller)
          const census = await participant.boundary.listManagedCommands(caller.nativeThreadId, {
            custodyId: scope.custodyId, afterCommandSequence: scope.afterCommandSequence,
            limit: 100, expectedSourceCommand: plan.command,
          }, t.signal)
          assert.equal(census.hasMore, false, 'fixture has more commands than its exact bounded census')
          return { fresh: true, complete: true, matches: census.commands.filter(command => command.sourceCommandMatches === true)
            .map(command => ({ command: plan.command, cwd: command.cwd, sourceCommandMatches: command.sourceCommandMatches,
              target: { ...binding(participant), turnId: command.turnId, itemId: command.itemId, processId: command.processId } })) }
        },
        async admissionHeld(caller: WireObject) { return (await state(participantFor(caller))).control!.held },
        async publishRegistration(caller: WireObject, action: string, publish: () => Promise<void>) {
          assert.equal((await state(participantFor(caller))).control!.held, true)
          const exact = binding(participantFor(caller))
          await coreFixture?.authorize(exact, exact, action)
          await publish()
        },
        async authorizeDelivery(caller: WireObject, sourceExecutionId: string) {
          assert.equal(participantFor(caller), successor)
          assert.equal(sourceExecutionId, originalCalculation.identity!.executionId)
          await coreFixture?.delivery(binding(successor), binding(originalCalculation))
        },
        async publishDelivery(caller: WireObject, sourceExecutionId: string, publish: () => Promise<void>) {
          assert.equal(participantFor(caller), successor)
          assert.equal(sourceExecutionId, originalCalculation.identity!.executionId)
          await coreFixture?.delivery(binding(successor), binding(originalCalculation))
          await publish()
        },
        async control(target: WireObject, operation: any) {
          const participant = participantFor(target)
          await coreFixture?.authorize(binding(participant), binding(participant), operation.action)
          let outcome = await participant.boundary.controlManagedCommand(target.nativeThreadId, operation)
          await until(async () => {
            if (outcome.state !== 'pending') return true
            outcome = await participant.boundary.controlManagedCommand(target.nativeThreadId, { ...operation, action: 'readOperation' })
            return outcome.state !== 'pending'
          })
          return outcome
        },
      },
    })
    const observeCalculationStop = async (executionId: string, calculationId: string, pauseOperationId: string): Promise<WireObject> => {
      const outcome = await calculationStore.stop(executionId, calculationId, pauseOperationId)
      const reason = typeof outcome.reason === 'string' ? outcome.reason : ''
      const native = outcome.nativeOutcome?.result
      // Closed state/identity facts only. Error text may contain paths or payloads;
      // retain its digest and expose a reason only when it is a bounded code.
      lastCalculationStopDiagnostic = {
        executionId, calculationId, state: outcome.state, disposition: outcome.disposition,
        reason: /^[a-z][a-z_]{0,95}$/.test(reason) ? reason : null,
        reasonBytes: Buffer.byteLength(reason, 'utf8'), reasonSha256: createHash('sha256').update(reason).digest('hex'),
        native: outcome.nativeOutcome ? { state: outcome.nativeOutcome.state,
          operationId: outcome.nativeOutcome.operationId, exited: native?.exited ?? null, exitCode: native?.exitCode ?? null,
          descendantStatus: native?.descendantStatus ?? null, snapshotMode: native?.snapshotMode ?? null,
          sourceCommandMatches: native?.sourceCommandMatches ?? null, errorPresent: native ? native.error !== null : null } : null,
        receipt: outcome.receipt ? { disposition: outcome.receipt.disposition, exitCode: outcome.receipt.exitCode } : null,
      }
      return outcome
    }
    const calculationPlan = (participant: Participant, resumeFrom: WireObject | null = null,
      resumeMaterials: WireObject | null = null): WireObject => {
      const plan: WireObject = {
        calculationId: 'native-sum-' + participant.label, runToken: randomUUID(), purpose: 'Preserve and resume the exact arithmetic accumulator',
        command: '', cwd: participant.workspace, source: { reference: 'fixture:inline-native-sum', identity: programIdentity },
        parameters: { total: 500 }, inputs: [], resumeFrom, resumeMaterials,
        progress: { reference: path.join(participant.workspace, 'sum.progress'), identity: 'fixture-sum-progress' },
        stop: { action: 'interrupt' }, qualification: { sourceIdentity: programIdentity,
          evidence: [{ reference: 'fixture:cooperative-sum-program', identity: programIdentity }],
          stoppingMechanism: 'SIGINT saves the counter and accumulator then exits 75',
          resumptionMechanism: 'Read and authenticate the delivered original arithmetic state',
          repeatedWorkBound: 'At most one arithmetic step while handling the signal',
          compatibility: 'Same exact program and total, original saved basis and separately delivered local mapping' },
        stateReceiptPath: path.join(participant.workspace, 'sum.receipt.json'),
        resume: { owner: 'native-fixture-sum', instructions: 'Use the delivered original state with the exact same total', needed: [] },
      }
      plan.command = calculationModule.calculationInlineCommand(program, plan)
      return plan
    }
    const startCalculation = async (participant: Participant, prepare: () => Promise<WireObject>): Promise<WireObject> => {
      assert.ok(participant.label === 'calculation' || participant.label === 'successor')
      await coreFixture?.prepareStart(participant.label)
      const started = participant.boundary.startManagedParticipant(participant.request, t.signal)
      let startError: unknown
      void started.catch(error => { startError = error })
      await until(() => { if (startError) throw startError; return participant.identity !== null })
      assert.equal(participant.requests, 0)
      assert.equal((await state(participant)).control!.held, true)
      await coreFixture?.materialized(participant.label, binding(participant))
      if (coreFixture && participant === successor) {
        // Transfer while the exact predecessor still exists, then close it
        // before copying/resuming its already collected original saved work.
        assert.equal((await originalCalculation.boundary.retireManagedParticipant(originalCalculation.identity!.threadId)).state, 'retired')
        await originalCalculation.boundary.stop()
        await coreFixture.reportExecution(binding(originalCalculation), 'stopped')
      }
      const plan = await prepare()
      calculationPlans.set(participant.label, plan)
      participant.bindingRelease.release()
      await started
      await coreFixture?.reportExecution(binding(participant), 'running')
      await until(async () => {
        const current = await state(participant)
        return participant.requests === 2 && current.control!.admittedTools === 0 &&
          current.control!.unresolvedCodeModeExecutions.length === 0 && current.control!.activeInference === 0 &&
          current.control!.activeOwnerOperations === 0 && current.pendingOwnerOperations === 0
      })
      await participant.boundary.holdManagedParticipant(participant.identity!.threadId)
      await until(async () => safelyHeld(await state(participant)))
      await coreFixture?.reportExecution(binding(participant), 'suspended')
      return plan
    }
    const originalPlan = await startCalculation(originalCalculation, async () => calculationPlan(originalCalculation))
    await until(() => fs.existsSync(originalPlan.progress.reference) && fs.statSync(originalPlan.progress.reference).size > 0)
    const originalId = originalCalculation.identity!
    const continuing = await calculationStore.stop(originalId.executionId, originalPlan.calculationId, 'native-quota', undefined, true)
    assert.equal(continuing.state, 'continuing')
    assert.equal(continuing.target.nativeThreadId, originalId.threadId)
    const { turnId, itemId, processId } = continuing.target
    const quotaPark = await originalCalculation.boundary.parkManagedParticipant(originalId.threadId, 'usage_limited', undefined,
      [{ executionId: originalId.executionId, nativeThreadId: originalId.threadId, custodyId: originalId.custodyId, turnId, itemId, processId }])
    assert.equal(quotaPark.state, 'inference_held_with_local_compute')
    const requestCount = originalCalculation.requests
    const progressAtHold = fs.statSync(originalPlan.progress.reference).size
    await until(() => fs.statSync(originalPlan.progress.reference).size > progressAtHold)
    assert.equal(originalCalculation.requests, requestCount, 'the bound local process advances while inference is held')
    assert.equal((await state(originalCalculation)).control!.activeInference, 0)
    let stoppedCalculation = await observeCalculationStop(originalCalculation.identity!.executionId, originalPlan.calculationId, 'native-fixture-pause')
    await until(async () => {
      if (stoppedCalculation.state === 'stopped') return true
      stoppedCalculation = await observeCalculationStop(originalCalculation.identity!.executionId, originalPlan.calculationId, 'native-fixture-pause')
      return stoppedCalculation.state === 'stopped'
    })
    assert.equal(stoppedCalculation.disposition, 'saved')
    assert.equal(stoppedCalculation.receipt.exitCode, 75)
    assert.equal(stoppedCalculation.settlement.descendantStatus, 'settled')
    const savedCount = stoppedCalculation.receipt.progress.completed
    assert.ok(savedCount > 0 && savedCount < 500)
    const originalSavedBytes = fs.readFileSync(stoppedCalculation.files[0].path)
    const savedBasis = calculationModule.calculationSavedBasis(stoppedCalculation.receipt, originalCalculation.identity!.executionId)
    if (!coreFixture) {
      assert.equal((await originalCalculation.boundary.retireManagedParticipant(originalCalculation.identity!.threadId)).state, 'retired')
      await originalCalculation.boundary.stop()
    }
    let delivered: WireObject | null = null
    const resumedPlan = await startCalculation(successor, async () => {
      const prepared = await calculationStore.prepareDelivery('native-fixture-delivery', binding(successor),
        originalCalculation.identity!.executionId, originalPlan.calculationId)
      assert.equal(prepared.resumeMaterials, null)
      delivered = await calculationStore.runDelivery('native-fixture-delivery-run', binding(successor),
        prepared.deliveryId, prepared.revision, async () => false)
      assert.equal(delivered!.state, 'completed')
      assert.deepEqual(delivered!.source.basis, savedBasis)
      assert.notEqual(delivered!.resumeMaterials.files[0].path, savedBasis.files[0].path)
      assert.equal(path.dirname(delivered!.resumeMaterials.files[0].path), successor.workspace)
      return calculationPlan(successor, savedBasis, delivered!.resumeMaterials)
    })
    await until(() => fs.existsSync(resumedPlan.stateReceiptPath))
    const resumedProgress = fs.readFileSync(resumedPlan.progress.reference, 'utf8')
    assert.ok(resumedProgress.startsWith('resumed-through:' + savedCount + '\n'))
    let finishedCalculation = await observeCalculationStop(successor.identity!.executionId, resumedPlan.calculationId, 'observe-completed-native-sum')
    await until(async () => {
      if (finishedCalculation.state === 'stopped') return true
      finishedCalculation = await observeCalculationStop(successor.identity!.executionId, resumedPlan.calculationId, 'observe-completed-native-sum')
      return finishedCalculation.state === 'stopped'
    })
    assert.equal(finishedCalculation.disposition, 'completed')
    assert.equal(finishedCalculation.receipt.exitCode, 0)
    assert.equal(finishedCalculation.settlement.descendantStatus, 'settled')
    assert.deepEqual(finishedCalculation.receipt.resumedFrom, savedBasis)
    assert.deepEqual(finishedCalculation.receipt.resumedMaterials, delivered!.resumeMaterials)
    const arithmetic = JSON.parse(fs.readFileSync(finishedCalculation.files[0].path, 'utf8'))
    assert.equal(arithmetic.n, 500)
    assert.equal(arithmetic.sum, 500 * 499 / 2)
    for (const [participant, plan] of [[originalCalculation, originalPlan], [successor, resumedPlan]] as const) {
      const starts = fs.readFileSync(path.join(participant.workspace, 'calculation-starts.jsonl'), 'utf8').trim().split('\n').map(line => JSON.parse(line))
      assert.equal(starts.length, 1, 'one native program started despite the discarded first result and retry')
      assert.equal(starts[0].calculationId, plan.calculationId)
      assert.ok(Number.isInteger(starts[0].pid) && starts[0].pid > 0)
    }
    assert.deepEqual(fs.readFileSync(savedBasis.files[0].path), originalSavedBytes)
    assert.equal((await calculationStore.continuation(successor.identity!.executionId, resumedPlan.calculationId)).resume, null)
    assert.equal((await successor.boundary.retireManagedParticipant(successor.identity!.threadId)).state, 'retired')
    if (coreFixture) {
      await coreFixture.reportExecution(binding(successor), 'stopped')
      await coreFixture.verifyColdReadback()
    }
    t.diagnostic('Real native sandbox calculation: supported SIGINT produced durable arithmetic with settled descendants; the original native Session closed; actual Host calculation delivery placed retained bytes in a distinct successor workspace; actual native execution resumed the original counter and accumulator and completed the exact sum. ' +
      (coreFixture ? 'Actual installed Core authorized exact native bindings, registration and delivery, transferred continuing ownership, denied retired control and preserved fresh-bridge readback. Fixed-program support remains fixture-authored; original Store/results retained.' : 'Core authorization/support are explicit fixture callbacks.'))
    checkProvider()
    passed = true
    t.diagnostic('Real native 0.169.0: code-mode/Host registration lineage and original command source comparison during the admitted callback, independent continuing Goals, held cognition with live command heartbeat/custody, current owner polls, natural descendant settlement before retirement, paginated attributed input, bounded helper retaining a yielded pure-runtime cell through turn completion and durable receipt acknowledgement. Abrupt supervisor loss belongs to the separate native verifier; compaction and model understanding were not evaluated.')
  } catch (error) {
    if (root) fs.writeFileSync(path.join(root, 'failure.json'), JSON.stringify({ phase, startupStep,
      name: error instanceof Error ? error.name : null,
      message: error instanceof Error ? error.message : String(error),
      stack: error instanceof Error ? error.stack : null,
      providerFailure: (providerFailure as Error | null)?.message ?? null }, null, 2) + '\n', { mode: 0o600 })
    // The selected run retains this closed diagnostic in its original TAP log.
    // Native error bodies remain private; counts and hashes identify read failure
    // without exporting provider payloads or scientific instructions/history.
    t.diagnostic(JSON.stringify({ phase, startupStep, lastStateDiagnostic, lastCalculationStopDiagnostic }))
    throw providerFailure ?? closedFailure(phase, error)
  } finally {
    cleaning = true
    // Release only this fixture's gates before closing its exact owned children.
    // Passing-path retirement/command/history assertions precede any stop call.
    for (const participant of participants) {
      participant.bindingRelease.release()
      participant.providerGate.release()
      participant.finalReplyGate.release()
      participant.commandProbeRelease.release()
      const release = path.join(participant.workspace, 'command-release')
      if (participant.label === 'role1' && !fs.existsSync(release)) fs.writeFileSync(release, 'fixture cleanup\n', { flag: 'wx' })
    }
    const stopped = await Promise.allSettled(participants.map(async participant => {
      const cleanupErrors: unknown[] = []
      if (participant.identity && participant.boundary.isReady()) {
        try { await participant.boundary.holdManagedParticipant(participant.identity.threadId) }
        catch (error) { cleanupErrors.push(error) }
        try {
          // Only failed disposable fixture execution gets an explicit interrupt.
          // Try retirement even if hold failed; passing coverage comes from the
          // earlier natural settlement, never from this cleanup containment.
          await participant.boundary.retireManagedParticipant(participant.identity.threadId, { interrupt: !passed })
        } catch (error) { cleanupErrors.push(error) }
      }
      try { await participant.boundary.stop() }
      catch (error) { cleanupErrors.push(error) }
      if (cleanupErrors.length) {
        if (root) fs.writeFileSync(path.join(root, `cleanup-failure.${participant.label}.json`), JSON.stringify({
          participant: participant.label, errors: cleanupErrors.map(error => ({
            name: error instanceof Error ? error.name : null,
            message: error instanceof Error ? error.message : String(error),
            stack: error instanceof Error ? error.stack : null,
          })),
        }, null, 2) + '\n', { mode: 0o600 })
        throw new AggregateError(cleanupErrors, 'fixture participant cleanup failed')
      }
    }))
    if (homeChanged) {
      if (priorHome === undefined) delete process.env.CODEX_HOME
      else process.env.CODEX_HOME = priorHome
    }
    if (server) {
      server.closeAllConnections()
      await new Promise<void>(resolve => server!.close(() => resolve()))
    }
    if (coreFixture) {
      await coreFixture.close(stopped.every(result => result.status === 'fulfilled'))
      t.diagnostic(`Original joined Core/native fixture retained at ${root}`)
    }
    // Failed fixture state remains in its selected run owner for diagnosis.
    // Never remove the supplied parent, donor, candidate tree or unrelated state.
    if (passed && stopped.every(result => result.status === 'fulfilled') && root && !coreFixture) fs.rmSync(root, { recursive: true })
    const rejected = stopped.find(result => result.status === 'rejected')
    if (rejected?.status === 'rejected') {
      const cleanupFailure = closedFailure('cleanup', rejected.reason)
      if (passed) throw cleanupFailure
      t.diagnostic(cleanupFailure.message) // Preserve the original failed assertion/RPC.
    }
  }
})

test('native managed sigterm settles live commands and code-mode terminate settles continuing cells', {
  skip: process.env.RH_MANAGED_NATIVE_CODEX ? false : 'requires the closed staging managed-native runtime selector',
  timeout: 120_000,
}, async t => {
  let root: string | null = null
  let server: http.Server | null = null
  let priorHome: string | undefined
  let homeChanged = false
  let providerFailure: Error | null = null
  let passed = false
  const boundaries: CodexAppServerBoundary[] = []
  const identities: Array<{ boundary: CodexAppServerBoundary; threadId: string }> = []
  const checkProvider = (): void => { if (providerFailure) throw providerFailure }
  const until = (predicate: () => boolean | Promise<boolean>, timeout = 20_000): Promise<void> =>
    untilNativeObservation(predicate, checkProvider, t.signal, timeout)
  try {
    assert.equal(process.platform, 'linux')
    const native = requiredPath('RH_MANAGED_NATIVE_CODEX')
    const catalog = requiredPath('RH_MANAGED_NATIVE_MODEL_CATALOG')
    const parent = requiredPath('RH_MANAGED_NATIVE_FIXTURE_ROOT')
    const repo = fs.realpathSync(path.resolve(path.dirname(catalog), '../../../../..'))
    const authorityRoot = path.join(repo, 'docs/systems/mathematical_research/Instructions')
    root = fs.mkdtempSync(path.join(parent, 'managed-native-stop-plumbing-'))
    const codexHome = path.join(root, 'codex-home')
    fs.mkdirSync(codexHome, { mode: 0o700 })
    const cmdWorkspace = path.join(root, 'cmd-workspace')
    const cellWorkspace = path.join(root, 'cell-workspace')
    const cmdAppCwd = path.join(root, 'cmd-app-server')
    const cellAppCwd = path.join(root, 'cell-app-server')
    for (const dir of [cmdWorkspace, cellWorkspace, cmdAppCwd, cellAppCwd]) fs.mkdirSync(dir)

    const scriptPath = path.join(cmdWorkspace, 'sigterm-probe.sh')
    fs.writeFileSync(scriptPath, [
      '#!/bin/sh', 'set -eu',
      "trap 'printf sigterm-observed > sigterm-observed; printf \"SIGTERM_PROBE_CLEAN_EXIT\\n\"; exit 77' TERM",
      'printf "SIGTERM_PROBE_STARTED\\n"',
      'i=0; while [ "$i" -lt 1200 ]; do i=$((i + 1)); sleep 0.05; done',
      'exit 98', '',
    ].join('\n'), { flag: 'wx', mode: 0o700 })

    let cmdReqCount = 0
    let cellReqCount = 0
    let observedCellId: string | null = null
    server = http.createServer(async (request, response) => {
      try {
        const chunks: Buffer[] = []
        for await (const chunk of request) chunks.push(Buffer.from(chunk))
        const body = JSON.parse(Buffer.concat(chunks).toString('utf8')) as WireObject
        const serialized = JSON.stringify(body.input)
        if (serialized.includes('STOP_PLUMBING_CMD_ACTOR')) {
          const seq = ++cmdReqCount
          if (seq === 1) {
            writeResponse(response, custom('cmd-sigterm-call',
              `text(await tools.exec_command(${JSON.stringify({ cmd: 'exec /bin/sh ./sigterm-probe.sh',
                workdir: cmdWorkspace, shell: '/bin/sh', login: false, yield_time_ms: 1000, max_output_tokens: 1000 })}));`), `cmd-${seq}`)
            return
          }
          assert.equal(seq, 2)
          writeResponse(response, message('cmd-actor-done'), `cmd-${seq}`)
          return
        }
        assert.ok(serialized.includes('STOP_PLUMBING_CELL_ACTOR'))
        const seq = ++cellReqCount
        if (seq === 1) {
          writeResponse(response, custom('cell-terminate-call',
            '// @exec: {"yield_time_ms": 10000, "max_output_tokens": 200}\n'
            + 'text("CELL_TERMINATE_STARTED");\n'
            + 'yield_control();\n'
            + 'await new Promise(resolve => setTimeout(resolve, 60000));\n'
            + 'text("CELL_TERMINATE_UNEXPECTED_FINISH");'), `cell-${seq}`)
          return
        }
        assert.equal(seq, 2)
        const out = outputFor(body, 'cell-terminate-call', 'custom_tool_call_output')
        const cellId = /^Script running with cell ID ([^\r\n]+)\r?\n/m.exec(out)?.[1]
        assert.ok(cellId, 'cell did not yield')
        observedCellId = cellId
        writeResponse(response, message('cell-actor-done'), `cell-${seq}`)
      } catch (error) {
        providerFailure ??= closedFailure('stop_plumbing_provider', error)
        if (!response.headersSent) response.writeHead(500, { 'Content-Length': 0 })
        response.end()
      }
    })
    server.on('upgrade', (_req, socket) => {
      socket.end('HTTP/1.1 426 Upgrade Required\r\nContent-Length: 0\r\nConnection: close\r\n\r\n')
    })
    await new Promise<void>((resolve, reject) => {
      server!.once('error', reject)
      server!.listen(0, '127.0.0.1', resolve)
    })
    const address = server.address()
    assert.ok(address && typeof address !== 'string')
    fs.writeFileSync(path.join(codexHome, 'config.toml'), [
      `model = "${MODEL}"`, 'model_provider = "openai"', 'cli_auth_credentials_store = "file"',
      'project_root_markers = []', `openai_base_url = "http://127.0.0.1:${address.port}/v1"`, '',
    ].join('\n'), { flag: 'wx', mode: 0o600 })
    priorHome = process.env.CODEX_HOME
    process.env.CODEX_HOME = codexHome
    homeChanged = true

    const startTurnActor = async (executionId: string, marker: string, workspace: string, appServerCwd: string) => {
      let identity: ManagedParticipantMaterializedIdentity | null = null
      const boundary = new CodexAppServerBoundary(native, workspace, {
        restartOnUnexpectedExit: false,
        goalPolicy: { permissionProfileId: 'managed-native-fixture', expectedCliVersion: CLI_VERSION,
          expectedModelProvider: 'openai', expectedModel: MODEL, reasoningEffort: 'ultra', modelCatalogPath: catalog,
          appServerCwd, protectedRoot: codexHome, readOnlyRoots: [repo, path.dirname(native)], networkAccess: false },
        trustedMcpServerIds: [], trustedAppIds: [],
        onGoalTermination: async () => undefined,
        onMissionFence: async () => undefined,
        async onManagedParticipantIdentityMaterialized(id) { identity = id },
        async dynamicToolHandler() { return { success: true, contentItems: [] } },
      })
      boundaries.push(boundary)
      await boundary.start(t.signal)
      await boundary.startManagedParticipant({
        executionId, mode: 'turn',
        objective: `${marker}: bounded native stop-plumbing fixture.`,
        developerInstructions: `${marker}. Credentialless native fixture only. ${HISTORICAL_MODEL_POLICY}`,
        instructionHierarchy: { authorityRoot, targetPath: authorityRoot },
        initialContextText: `${marker}: initial context.`,
        dynamicTools: [],
        initialInput: { deliveryId: `${executionId}-initial`, text: `${marker}: run fixture.` },
      }, t.signal)
      assert.ok(identity)
      const bound: ManagedParticipantMaterializedIdentity = identity
      identities.push({ boundary, threadId: bound.threadId })
      return { boundary, identity: bound }
    }

    // 1. Live sandboxed command stopped cleanly with action: 'sigterm' -> exited + descendantStatus: 'settled'
    const cmdActor = await startTurnActor('stop-plumbing-cmd', 'STOP_PLUMBING_CMD_ACTOR', cmdWorkspace, cmdAppCwd)
    await until(async () => {
      const s = await cmdActor.boundary.readManagedParticipantState(cmdActor.identity.threadId, t.signal)
      assertFreshFixtureState(s)
      return s.activeTurnId === null && s.control?.activeInference === 0 && s.control?.admittedTools === 0
        && s.commands.some(c => c.status === 'inProgress' && typeof c.processId === 'string')
    })
    await cmdActor.boundary.holdManagedParticipant(cmdActor.identity.threadId)
    const beforeSigterm = await cmdActor.boundary.readManagedParticipantState(cmdActor.identity.threadId, t.signal)
    assertFreshFixtureState(beforeSigterm)
    const liveCmd = beforeSigterm.commands.find(c => c.status === 'inProgress' && typeof c.processId === 'string')
    assert.ok(liveCmd && liveCmd.processId)
    const sigtermOutcome = await cmdActor.boundary.controlManagedCommand(cmdActor.identity.threadId, {
      operationId: 'native-sigterm-op-1', custodyId: cmdActor.identity.custodyId,
      itemId: liveCmd.itemId, processId: liveCmd.processId, action: 'sigterm',
    })
    assert.equal(sigtermOutcome.state, 'completed')
    assert.equal(sigtermOutcome.reason, null)
    assert.equal(sigtermOutcome.result?.controlApplied, true)
    let pollSeq = 0
    let settledOutcome: ManagedParticipantCommandOutcome | null = null
    await until(async () => {
      const polled = await cmdActor.boundary.controlManagedCommand(cmdActor.identity.threadId, {
        operationId: `native-sigterm-poll-${++pollSeq}`, custodyId: cmdActor.identity.custodyId,
        itemId: liveCmd.itemId, processId: liveCmd.processId!, action: 'poll',
      })
      if (polled.state === 'completed' && polled.result?.exited && polled.result.descendantStatus === 'settled') {
        settledOutcome = polled
        return true
      }
      return false
    })
    assert.ok(settledOutcome)
    assert.equal((settledOutcome as ManagedParticipantCommandOutcome).result!.exitCode, 77)
    assert.equal((settledOutcome as ManagedParticipantCommandOutcome).result!.descendantStatus, 'settled')
    assert.ok((settledOutcome as ManagedParticipantCommandOutcome).result!.output.includes('SIGTERM_PROBE_CLEAN_EXIT'))
    assert.equal(fs.readFileSync(path.join(cmdWorkspace, 'sigterm-observed'), 'utf8'), 'sigterm-observed')
    assert.equal((await cmdActor.boundary.retireManagedParticipant(cmdActor.identity.threadId)).state, 'retired')

    // 2. Live yielded Code Mode cell stopped cleanly with action: 'terminate' -> Terminated + acknowledged + retired
    const cellActor = await startTurnActor('stop-plumbing-cell', 'STOP_PLUMBING_CELL_ACTOR', cellWorkspace, cellAppCwd)
    await until(async () => {
      const s = await cellActor.boundary.readManagedParticipantState(cellActor.identity.threadId, t.signal)
      assertFreshFixtureState(s)
      return observedCellId !== null && s.activeTurnId === null && s.control?.activeInference === 0
        && s.control?.admittedTools === 0 && s.control?.unresolvedCodeModeExecutions.length === 1
    })
    await cellActor.boundary.holdManagedParticipant(cellActor.identity.threadId)
    const beforeCell = await cellActor.boundary.readManagedParticipantState(cellActor.identity.threadId, t.signal)
    assertFreshFixtureState(beforeCell)
    const unresolved = beforeCell.control!.unresolvedCodeModeExecutions[0]!
    assert.equal(unresolved.cellId, observedCellId)
    const selector = { custodyId: cellActor.identity.custodyId, turnId: unresolved.turnId,
      callId: unresolved.callId, cellId: unresolved.cellId! }

    const polled = await cellActor.boundary.controlManagedCodeMode(cellActor.identity.threadId, {
      ...selector, operationId: 'native-cell-poll-0', action: 'poll',
    })
    assert.equal(polled.state, 'completed')
    assert.equal(polled.result?.source, 'live')
    assert.equal(polled.result?.terminal, false)
    assert.ok(Object.hasOwn(polled.result!.runtimeResponse, 'Yielded'))
    const pollAck = await cellActor.boundary.controlManagedCodeMode(cellActor.identity.threadId, {
      ...selector, operationId: 'native-cell-poll-0', action: 'acknowledge',
    })
    assert.equal(pollAck.result?.acknowledged, true)
    assert.equal((await cellActor.boundary.readManagedParticipantState(cellActor.identity.threadId, t.signal))
      .control!.unresolvedCodeModeExecutions.length, 1)

    const terminated = await cellActor.boundary.controlManagedCodeMode(cellActor.identity.threadId, {
      ...selector, operationId: 'native-cell-term-1', action: 'terminate',
    })
    assert.equal(terminated.state, 'completed')
    assert.equal(terminated.reason, null)
    assert.equal(terminated.result?.source, 'live')
    assert.equal(terminated.result?.terminal, true)
    assert.equal(terminated.result?.acknowledged, false)
    assert.ok(Object.hasOwn(terminated.result!.runtimeResponse, 'Terminated'))
    const replayed = await cellActor.boundary.controlManagedCodeMode(cellActor.identity.threadId, {
      ...selector, operationId: 'native-cell-term-1', action: 'readOperation',
    })
    assert.deepEqual(replayed, terminated)
    const mismatchedAction = await cellActor.boundary.controlManagedCodeMode(cellActor.identity.threadId, {
      ...selector, operationId: 'native-cell-term-1', action: 'poll',
    })
    assert.equal(mismatchedAction.state, 'uncertain')
    const termAck = await cellActor.boundary.controlManagedCodeMode(cellActor.identity.threadId, {
      ...selector, operationId: 'native-cell-term-1', action: 'acknowledge',
    })
    assert.equal(termAck.state, 'completed')
    assert.equal(termAck.result?.acknowledged, true)
    assert.equal(termAck.result?.terminal, true)
    const afterCell = await cellActor.boundary.readManagedParticipantState(cellActor.identity.threadId, t.signal)
    assertFreshFixtureState(afterCell)
    assert.deepEqual(afterCell.control!.unresolvedCodeModeExecutions, [])
    assert.equal((await cellActor.boundary.retireManagedParticipant(cellActor.identity.threadId)).state, 'retired')
    checkProvider()
    passed = true
  } finally {
    await Promise.allSettled(identities.map(async ({ boundary, threadId }) => {
      if (boundary.isReady()) {
        await boundary.holdManagedParticipant(threadId).catch(() => undefined)
        await boundary.retireManagedParticipant(threadId, { interrupt: !passed }).catch(() => undefined)
      }
    }))
    await Promise.allSettled(boundaries.map(boundary => boundary.stop()))
    if (homeChanged) {
      if (priorHome === undefined) delete process.env.CODEX_HOME
      else process.env.CODEX_HOME = priorHome
    }
    if (server) {
      server.closeAllConnections()
      await new Promise<void>(resolve => server!.close(() => resolve()))
    }
    if (passed && root) fs.rmSync(root, { recursive: true })
  }
})

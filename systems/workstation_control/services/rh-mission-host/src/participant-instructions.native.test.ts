/**
 * Staging-only, credentialless qualification of Host release rebinding against
 * the pinned native App Server. Held recovery admits no inference. Explicit
 * repaired-Goal and retained-family activations receive scripted responses from
 * the private loopback endpoint, without credentials or external model work. Native startup
 * WebSocket setup is refused without accepting a WebSocket.
 * The staging runner supplies the three RH_MANAGED_NATIVE_* selectors and owns
 * the private network namespace and authenticated existing native product.
 */
import assert from 'node:assert/strict'
import { createHash, randomUUID } from 'node:crypto'
import fs from 'node:fs'
import http from 'node:http'
import path from 'node:path'
import type { Duplex } from 'node:stream'
import test from 'node:test'

import {
  CodexAppServerBoundary,
  ManagedParticipantRecoveryPreflightError,
  boundaryErrorLogFields,
  resolveGoalEpochInstructions,
  type CodexAppServerBoundaryOptions,
  type ManagedParticipantClosedCustody,
  type ManagedParticipantItemPage,
  type ManagedParticipantMaterializedIdentity,
  type ManagedParticipantRequest,
  type ManagedParticipantState,
  type ThreadGoal,
} from '../../../packages/codex-thread-core/dist/index.js'
import { PINNED_CODEX_CLI_VERSION, PINNED_MODEL, PINNED_MODEL_CATALOG_RELATIVE_PATH,
  readReleaseModelRuntimeProfile, RELEASE_CODEX_CLI_RELATIVE_PATH } from './config.js'
import { CalculationDeployment } from './participant-calculation-deployment.js'
import { effectiveParticipantInstructions, resolveParticipantInstructions } from './participant-instructions.js'
import { effectiveParticipantModelRequest } from './participant-model-policy.js'
import { deliverCurrentMissionPurpose, deliverHeldHelperRecovery, deliverParticipantRuntimePolicy, participantRuntimeHelperAuthorityText, participantRuntimePolicyText } from './participant-runtime-policy.js'
import { helperRecoveryText, interruptedDirectHelpers, parkedDirectHelpers } from './participant-helper-recovery.js'
import type { ParticipantClosedNativeCustody, ParticipantExecutionRecord } from './participant-state.js'
import { PARTICIPANT_RESULT_PAGE_BYTES, ParticipantOperationCustody, ParticipantResultCustody } from './participant-results.js'
import { ParticipantCommunications, participantDigest, type ParticipantCommunication } from './participant-communications.js'
import { participantGoalObjective } from './participant-host.js'
import { BSD_PROJECT_ID, projectGuidePath } from './scientific-project.js'

const MODEL = 'gpt-6.2-astra'
const CLI_VERSION = '0.169.0'
const CATALOG = 'systems/workstation_control/services/rh-mission-host/assets/codex-model-catalog.0.169.0.json'
const INSTRUCTIONS = 'docs/systems/mathematical_research/Instructions'

function object(value: unknown): Record<string, any> {
  return value !== null && typeof value === 'object' && !Array.isArray(value)
    ? value as Record<string, any> : {}
}

function requiredPath(name: string): string {
  const value = process.env[name]
  assert.ok(value && path.isAbsolute(value), 'native fixture requires an explicit absolute selector')
  const canonical = fs.realpathSync(value)
  assert.equal(value, canonical, 'native fixture selector must be physical')
  return canonical
}

const SAFE_DIAGNOSTIC_VALUES = new Set(['fresh', 'partial', 'cached', 'parked', 'retained_execution',
  'initial', 'recover', 'resume', 'active', 'parking', 'suspended', 'paused', 'usageLimited', 'complete',
  'goal', 'turn', 'connection_lifetime', 'recovered_partial', 'closed_custody', 'bind', 'hold', 'release',
  'ready', 'idle', 'failed', 'completed'])
const SAFE_DIAGNOSTIC_METHODS = new Set(['initialize', 'config/read', 'thread/start', 'thread/resume',
  'thread/read', 'thread/list', 'thread/inject_items', 'thread/items/list', 'thread/turns/list',
  'thread/goal/get', 'thread/goal/set', 'thread/goal/clear', 'thread/archive', 'thread/managed/control',
  'thread/managed/commands', 'thread/managed/command', 'thread/managed/codeMode', 'turn/start', 'turn/interrupt'])

function diagnosticValue(value: unknown): unknown {
  if (value === null || typeof value === 'boolean' || (typeof value === 'number' && Number.isFinite(value))) return value
  if (typeof value === 'string' && SAFE_DIAGNOSTIC_VALUES.has(value)) return value
  return { type: Array.isArray(value) ? 'array' : typeof value,
    ...(Array.isArray(value) ? { length: value.length } : {}) }
}

/** Structural assertions are useful; instruction/history bodies and raw native errors stay private. */
function failureCauses(error: unknown): Array<Record<string, unknown>> {
  const causes: Array<Record<string, unknown>> = []
  const seen = new Set<Error>()
  const pending: Array<{ error: unknown; relation: string }> = [{ error, relation: 'original' }]
  while (pending.length > 0 && causes.length < 8) {
    const { error: current, relation } = pending.shift()!
    if (!(current instanceof Error) || seen.has(current)) continue
    seen.add(current)
    const details = current as Error & { jsonRpcMethod?: unknown; jsonRpcCode?: unknown;
      operator?: unknown; actual?: unknown; expected?: unknown }
    const frames = (current.stack ?? '').split('\n').flatMap(line => {
      const match = /[/\\]((?:participant-instructions\.native\.test|boundary)\.[jt]s):(\d{1,8}):(\d{1,8})\)?$/.exec(line)
      return match ? [`${match[1]}:${match[2]}:${match[3]}`] : []
    }).slice(0, 8)
    causes.push({ ...boundaryErrorLogFields(current), relation, frames,
      method: typeof details.jsonRpcMethod === 'string' && SAFE_DIAGNOSTIC_METHODS.has(details.jsonRpcMethod) ? details.jsonRpcMethod : null,
      rpc_code: typeof details.jsonRpcCode === 'number' && Number.isSafeInteger(details.jsonRpcCode) ? details.jsonRpcCode : null,
      ...(current.name === 'AssertionError' ? {
        assertion_operator: typeof details.operator === 'string' && ['strictEqual', 'notStrictEqual', 'deepStrictEqual', 'notDeepStrictEqual', '==', '!=', 'fail', 'ok'].includes(details.operator)
          ? details.operator : null,
        actual: diagnosticValue(details.actual), expected: diagnosticValue(details.expected),
      } : {}),
      message_bytes: Buffer.byteLength(current.message, 'utf8'),
      message_sha256: createHash('sha256').update(current.message, 'utf8').digest('hex') })
    if (current.cause !== undefined) pending.push({ error: current.cause, relation: 'cause' })
    if (current instanceof AggregateError) for (const nested of current.errors) pending.push({ error: nested, relation: 'aggregate_member' })
  }
  return causes
}

/** Every observed request is sent unchanged to the real native child. */
class ObservedBoundary extends CodexAppServerBoundary {
  readonly methods: string[] = []
  readonly actions: string[] = []
  readonly resumeInstructions: string[] = []
  private seedReleasePermitted = false
  private seedReleaseSubmitted = false
  private carrierResume: { objective: string; releases: number; goalSets: number } | null = null

  protected override request(method: string, params: unknown, signal?: AbortSignal, phase?: string): Promise<any> {
    this.methods.push(method)
    const input = object(params)
    if (method === 'thread/resume') this.resumeInstructions.push(String(input.developerInstructions))
    // Only the explicit repaired-Goal resume below can activate scripted work.
    // No turn/start or rewritten native mutation is used by this fixture.
    assert.notEqual(method, 'turn/start')
    if (method === 'thread/goal/set' && input.status === 'active') {
      assert.ok(this.carrierResume)
      assert.equal(input.objective, this.carrierResume.objective)
      assert.equal(++this.carrierResume.goalSets, 1)
    } else if (method === 'thread/goal/set') assert.equal(input.status, 'paused')
    if (method === 'thread/managed/control') {
      this.actions.push(String(input.action))
      if (input.action === 'release') {
        if (this.carrierResume) assert.equal(++this.carrierResume.releases, 1)
        else {
          assert.equal(this.seedReleasePermitted, true)
          assert.equal(this.seedReleaseSubmitted, false)
          this.seedReleaseSubmitted = true
        }
      }
    }
    return super.request(method, params, signal, phase)
  }

  async resumeRepairedCarrier(threadId: string, request: ManagedParticipantRequest, signal: AbortSignal): Promise<void> {
    assert.equal(this.carrierResume, null)
    const permitted = { objective: request.objective, releases: 0, goalSets: 0 }
    this.carrierResume = permitted
    try {
      const identity = await this.resumeManagedParticipant(threadId, request, signal)
      assert.equal(identity.threadId, threadId)
      assert.equal(identity.executionId, request.executionId)
      assert.equal(permitted.releases, 1)
      assert.equal(permitted.goalSets, 1)
    } finally { this.carrierResume = null }
  }

  async createPausedGoal(threadId: string, objective: string): Promise<ThreadGoal> {
    const before = await this.readManagedParticipantState(threadId)
    assertHeld(before)
    assert.equal(before.goal, null)
    assert.equal(before.control!.commandSequence, 0)
    assert.equal(this.seedReleaseSubmitted, false)
    const control = async (action: 'release' | 'hold'): Promise<void> => {
      const response = object(await this.request('thread/managed/control', {
        threadId, executionId: before.control!.executionId, action,
      }))
      const actual = object(response.result ?? response)
      assert.equal(actual.executionId, before.control!.executionId)
      assert.equal(actual.custodyId, before.control!.custodyId)
      assert.equal(actual.held, action === 'hold')
      for (const name of ['commandSequence', 'admittedTools', 'activeInference', 'activeOwnerOperations', 'blockedTools', 'waitingInference']) {
        assert.equal(actual[name], 0)
      }
      assert.deepEqual(actual.unresolvedCodeModeExecutions, [])
    }
    // Native objective creation is intentionally gated even when status=paused.
    // Only this empty fixture Session briefly opens admission: there is no Goal,
    // turn, waiting inference or command to release, and no turn is submitted.
    // The actual native verifier also seeds an objective directly as paused.
    this.seedReleasePermitted = true
    try {
      await control('release')
      const reply = object(await this.request('thread/goal/set', { threadId, objective, status: 'paused' }))
      const goal = object(reply.result ?? reply).goal as ThreadGoal
      assert.equal(goal.threadId, threadId)
      assert.equal(goal.objective, objective)
      assert.equal(goal.status, 'paused')
      return goal
    } finally {
      this.seedReleasePermitted = false
      await control('hold')
    }
  }

  async fixtureRolloutPath(threadId: string): Promise<string> {
    const response = object(await this.request('thread/read', { threadId, includeTurns: false }))
    const thread = object(object(response.result ?? response).thread)
    assert.equal(thread.id, threadId)
    assert.equal(typeof thread.path, 'string')
    return thread.path as string
  }
}

/** Only this credentialless fixture's generated native history is inspected. */
function fixtureContextSnapshot(rolloutPath: string, codexHome: string, threadId: string, seed: string) {
  assert.ok(path.isAbsolute(rolloutPath))
  const sessions = path.join(fs.realpathSync(codexHome), 'sessions')
  assert.equal(fs.realpathSync(rolloutPath), rolloutPath)
  const relative = path.relative(sessions, rolloutPath)
  assert.ok(relative !== '' && !path.isAbsolute(relative) && relative !== '..' && !relative.startsWith(`..${path.sep}`))
  const stat = fs.lstatSync(rolloutPath)
  assert.ok(stat.isFile() && !stat.isSymbolicLink() && stat.size > 0 && stat.size <= 2 * 1024 * 1024)
  const text = fs.readFileSync(rolloutPath, 'utf8')
  assert.ok(text.endsWith('\n'))
  const rows = text.trimEnd().split('\n').map(line => object(JSON.parse(line)))
  const sessionsMeta = rows.filter(row => row.type === 'session_meta')
  assert.equal(sessionsMeta.length, 1)
  assert.equal(object(sessionsMeta[0]!.payload).id, threadId)
  const responses = rows.filter(row => row.type === 'response_item').map(row => object(row.payload))
  const seedMessages = responses.filter(item => item.type === 'message' && item.role === 'assistant'
    && Array.isArray(item.content) && item.content.some((part: unknown) => {
      const content = object(part)
      return content.type === 'output_text' && content.text === seed
    }))
  assert.equal(seedMessages.length, 1)
  assert.deepEqual(seedMessages[0]!.content, [{ type: 'output_text', text: seed }])
  return { response_items: responses.length,
    response_items_sha256: createHash('sha256').update(JSON.stringify(responses)).digest('hex'),
    response_item_sha256: responses.map(item => createHash('sha256').update(JSON.stringify(item)).digest('hex')),
    initial_context_sha256: createHash('sha256').update(seed).digest('hex'), initial_context_occurrences: seedMessages.length }
}

function assertHeld(state: ManagedParticipantState): void {
  assert.equal(state.freshness, 'fresh')
  assert.deepEqual(state.readErrors, [])
  assert.ok(state.control)
  assert.equal(state.control.held, true)
  assert.equal(state.control.activeInference, 0)
  assert.equal(state.control.admittedTools, 0)
  assert.equal(state.control.activeOwnerOperations, 0)
  assert.equal(state.control.waitingInference, 0)
  assert.equal(state.control.blockedTools, 0)
  assert.deepEqual(state.control.unresolvedCodeModeExecutions, [])
  assert.equal(state.pendingOwnerOperations, 0)
  assert.deepEqual(state.uncertainInputs, [])
  assert.deepEqual(state.commands, [])
  assert.equal(state.activeTurnId, null)
}

async function history(boundary: CodexAppServerBoundary, threadId: string, signal: AbortSignal): Promise<ManagedParticipantItemPage['data']> {
  const rows: ManagedParticipantItemPage['data'][number][] = []
  const cursors = new Set<string>()
  let cursor: string | null = null
  let count = 0
  do {
    const page: ManagedParticipantItemPage = await boundary.listManagedParticipantItems(threadId,
      { cursor, limit: 1, sortDirection: 'asc' }, signal)
    rows.push(...page.data)
    cursor = page.nextCursor
    assert.ok(++count <= 32, 'bounded seed history unexpectedly expanded')
    if (cursor !== null) {
      assert.equal(cursors.has(cursor), false)
      cursors.add(cursor)
    }
  } while (cursor !== null)
  return rows
}

test('native held Role1 receives changed current instructions while preserving original history; resumed researcher receives the depth rule', {
  skip: process.env.RH_MANAGED_NATIVE_CODEX ? false : 'requires the closed staging managed-native runtime selector',
  timeout: 90_000,
}, async t => {
  let phase = 'setup'
  let root: string | null = null
  let server: http.Server | null = null
  let priorHome: string | undefined
  let homeChanged = false
  let ordinaryHttpRequests = 0
  let refusedWebsocketSetups = 0
  let unexpectedWebsocketSetups = 0
  let scriptedRequests = 0
  let scriptedHandler: ((request: http.IncomingMessage, response: http.ServerResponse) => Promise<void>) | null = null
  let providerFailure: unknown = null
  const upgradeSockets = new Set<Duplex>()
  const providerRequestMetadata: Array<Record<string, unknown>> = []
  const recordProviderRequest = (kind: 'http' | 'upgrade', request: http.IncomingMessage): void => {
    if (providerRequestMetadata.length >= 16) return
    const target = request.url ?? ''
    providerRequestMetadata.push({ kind,
      method: ['GET', 'POST', 'PUT', 'PATCH', 'DELETE', 'HEAD', 'OPTIONS', 'CONNECT', 'TRACE'].includes(request.method ?? '')
        ? request.method : 'other',
      target: target === '/v1/responses' ? '/v1/responses' : 'other',
      target_bytes: Buffer.byteLength(target), target_sha256: createHash('sha256').update(target).digest('hex'),
      websocket_upgrade: request.headers.upgrade?.toLowerCase() === 'websocket',
      authorization_present: request.headers.authorization !== undefined })
  }
  const providerObservation = () => ({ ordinary_http_requests: ordinaryHttpRequests,
    scripted_loopback_requests: scriptedRequests,
    refused_websocket_setups: refusedWebsocketSetups, unexpected_websocket_setups: unexpectedWebsocketSetups,
    request_metadata: providerRequestMetadata.slice() })
  const assertNoInferenceRequests = (): void => {
    if (providerFailure !== null) throw providerFailure
    assert.equal(ordinaryHttpRequests, 0)
    assert.equal(unexpectedWebsocketSetups, 0)
  }
  let passed = false
  let primaryFailure: Record<string, unknown> | null = null
  const owned: Array<{ boundary: ObservedBoundary; threadId: string | null; closed: boolean; closes: number }> = []
  const methodTrail = () => owned.map((holder, index) => ({ boundary: index,
    has_thread: holder.threadId !== null, closed: holder.closed, physical_closes: holder.closes,
    methods: holder.boundary.methods.filter(method => SAFE_DIAGNOSTIC_METHODS.has(method)).slice(-32) }))
  const until = async (predicate: () => boolean | Promise<boolean>): Promise<void> => {
    const deadline = Date.now() + 5_000
    while (!await predicate()) {
      t.signal.throwIfAborted()
      assert.ok(Date.now() < deadline, 'bounded native fixture observation did not settle')
      await new Promise(resolve => setTimeout(resolve, 10))
    }
  }
  try {
    assert.equal(process.platform, 'linux')
    for (const name of ['OPENAI_API_KEY', 'CODEX_API_KEY', 'OPENAI_ACCESS_TOKEN']) {
      assert.equal(Boolean(process.env[name]), false, 'fixture must not inherit provider credentials')
    }
    const native = requiredPath('RH_MANAGED_NATIVE_CODEX')
    const catalog = requiredPath('RH_MANAGED_NATIVE_MODEL_CATALOG')
    const parent = requiredPath('RH_MANAGED_NATIVE_FIXTURE_ROOT')
    assert.ok(fs.statSync(native).isFile())
    assert.ok(fs.statSync(path.join(path.dirname(native), 'codex-code-mode-host')).isFile())
    assert.ok(fs.statSync(catalog).isFile() && fs.statSync(parent).isDirectory())
    assert.deepEqual(fs.readdirSync(parent), [])
    const repo = fs.realpathSync(path.resolve(path.dirname(catalog), '../../../../..'))
    assert.equal(catalog, path.join(repo, CATALOG))
    root = fs.mkdtempSync(path.join(parent, 'instruction-recovery-'))
    const codexHome = path.join(root, 'codex-home')
    const workspace = path.join(root, 'participant-workspace')
    const appServerCwd = path.join(root, 'app-server')
    for (const directory of [codexHome, workspace, appServerCwd]) fs.mkdirSync(directory, { mode: 0o700 })
    const releaseA = path.join(root, 'release-a')
    const releaseB = path.join(root, 'release-b')
    const relativeSources = [path.join(INSTRUCTIONS, 'AGENTS.md'), path.join(INSTRUCTIONS, 'executive', 'AGENTS.md'),
      path.join(INSTRUCTIONS, 'executive', 'role1', 'AGENTS.md'), path.join(INSTRUCTIONS, 'Researcher.md'), CATALOG]
    for (const relative of relativeSources) {
      const original = path.join(repo, relative)
      const stat = fs.lstatSync(original)
      assert.ok(stat.isFile() && !stat.isSymbolicLink())
      const bytes = fs.readFileSync(original)
      for (const release of [releaseA, releaseB]) {
        const destination = path.join(release, relative)
        fs.mkdirSync(path.dirname(destination), { recursive: true, mode: 0o700 })
        fs.writeFileSync(destination, bytes, { flag: 'wx', mode: 0o400 })
        assert.ok(fs.readFileSync(destination).equals(bytes))
      }
    }
    server = http.createServer(async (request, response) => {
      if (scriptedHandler !== null) {
        try {
          assert.equal(++scriptedRequests, 1)
          recordProviderRequest('http', request)
          await scriptedHandler(request, response)
        } catch (error) {
          providerFailure = error
          request.resume()
          response.writeHead(503, { 'Content-Type': 'application/json' })
          response.end('{"error":{"message":"Scripted fixture request failed"}}')
        }
        return
      }
      ordinaryHttpRequests++
      recordProviderRequest('http', request)
      request.resume()
      response.writeHead(503, { 'Content-Type': 'application/json' })
      response.end('{"error":{"message":"Inference is forbidden in the held recovery fixture"}}')
    })
    // The pinned native startup prewarm tries a WebSocket connection before any
    // Goal activation. Its supported 426 fallback ends prewarm without HTTP
    // inference. Refuse the handshake; never accept a WebSocket or its payload.
    server.on('upgrade', (request, socket) => {
      recordProviderRequest('upgrade', request)
      if (request.method === 'GET' && request.url === '/v1/responses'
        && request.headers.upgrade?.toLowerCase() === 'websocket'
        && request.headers.authorization === undefined) refusedWebsocketSetups++
      else unexpectedWebsocketSetups++
      upgradeSockets.add(socket)
      socket.once('close', () => upgradeSockets.delete(socket))
      socket.once('error', () => socket.destroy())
      socket.end('HTTP/1.1 426 Upgrade Required\r\nContent-Length: 0\r\nConnection: close\r\n\r\n', () => socket.destroy())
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
    assert.equal(fs.existsSync(path.join(codexHome, 'auth.json')), false)
    priorHome = process.env.CODEX_HOME
    process.env.CODEX_HOME = codexHome
    homeChanged = true
    const make = (release: string, onIdentity: NonNullable<CodexAppServerBoundaryOptions['onManagedParticipantIdentityMaterialized']>, executionWorkspace = workspace) => {
      const holder = { boundary: null as unknown as ObservedBoundary, threadId: null as string | null, closed: false, closes: 0 }
      holder.boundary = new ObservedBoundary(native, executionWorkspace, {
        restartOnUnexpectedExit: false,
        goalPolicy: { permissionProfileId: 'managed-native-instruction-recovery', expectedCliVersion: CLI_VERSION,
          expectedModelProvider: 'openai', expectedModel: MODEL, reasoningEffort: 'ultra',
          modelCatalogPath: path.join(release, CATALOG), appServerCwd, protectedRoot: codexHome,
          readOnlyRoots: [release, path.dirname(native)], networkAccess: false },
        trustedMcpServerIds: [], trustedAppIds: [],
        onGoalTermination: async () => undefined, onMissionFence: async () => undefined,
        onManagedParticipantIdentityMaterialized: async identity => {
          holder.threadId = identity.threadId
          return onIdentity(identity)
        },
        onExecutionObservation: event => {
          if (event.source_method === 'core/native_process/close') holder.closes++
        },
      })
      owned.push(holder)
      return holder
    }
    const close = async (holder: typeof owned[number]): Promise<void> => {
      await holder.boundary.stop()
      await until(() => holder.closes === 1)
      assert.equal(holder.boundary.isReady(), false)
      holder.closed = true
    }
    const request: ManagedParticipantRequest = {
      executionId: 'native-instruction-recovery-role1', mode: 'goal',
      objective: 'Preserve this held fixture assignment across an equivalent release path.',
      developerInstructions: 'Credentialless native transport fixture; remain held without scientific work.',
      instructionHierarchy: resolveParticipantInstructions(releaseA, 'role1').instructionHierarchy,
      initialContextText: 'Original fixture context: preserve this exact retained history through recovery.',
      dynamicTools: [],
    }
    const note = 'The retained argument uses an independent pair of bounds.'
    const firstOpening = request.initialContextText + '\nOne-time succession note:\n' + note
    const originalRequest = structuredClone(request)
    let initialIdentity: ManagedParticipantMaterializedIdentity | null = null
    phase = 'seed_held_native_thread'
    const original = make(releaseA, async identity => {
      phase = 'seed_initial_binding'
      assert.equal(identity.activation, 'initial')
      assert.equal(identity.executionId, request.executionId)
      initialIdentity = identity
      // Park while the exact initial binding still has no Goal/history. This
      // uses the existing native empty-origin rule, not a missing-history guess.
      const parked = await original.boundary.parkManagedParticipant(identity.threadId, 'operator_stop')
      assert.equal(parked.state, 'parked')
      assertHeld(parked.participant)
      assert.equal(parked.participant.goal, null)
      phase = 'seed_initial_context_append'
      return { initialContextText: firstOpening }
    })
    const started = await original.boundary.startManagedParticipant(request, t.signal)
    assert.ok(initialIdentity)
    assert.equal(started.threadId, original.threadId)
    assert.equal(original.boundary.methods.filter(method => method === 'thread/inject_items').length, 1)
    assertNoInferenceRequests()
    phase = 'seed_create_paused_goal'
    const seededGoal = await original.boundary.createPausedGoal(started.threadId, request.objective)
    phase = 'seed_park_and_read_history'
    const parked = await original.boundary.parkManagedParticipant(started.threadId, 'operator_stop')
    assert.equal(parked.state, 'parked')
    assertHeld(parked.participant)
    assert.deepEqual(parked.participant.goal, seededGoal)
    assert.equal(parked.participant.commandCoverage, 'connection_lifetime')
    // items/list projects turn-associated items. This held seed deliberately has
    // no ordinary turn, so verify its pre-turn Context in the native rollout
    // that inject_items acknowledged only after a strict append and flush.
    const originalHistory = await history(original.boundary, started.threadId, t.signal)
    phase = 'seed_read_retained_context'
    const rolloutPath = await original.boundary.fixtureRolloutPath(started.threadId)
    const originalContext = fixtureContextSnapshot(rolloutPath, codexHome, started.threadId, firstOpening)
    const oldCustodyId = parked.participant.control!.custodyId
    const originalGoal = structuredClone(parked.participant.goal)
    const beforeClose = original.boundary.methods.length
    await close(original)
    assert.equal(original.boundary.methods.slice(beforeClose).some(method =>
      ['thread/goal/set', 'thread/goal/clear', 'thread/archive', 'turn/interrupt'].includes(method)), false)
    assert.deepEqual(fixtureContextSnapshot(rolloutPath, codexHome, started.threadId, firstOpening), originalContext)
    const proof: ManagedParticipantClosedCustody = {
      custodyId: oldCustodyId, executionId: started.executionId, nativeThreadId: started.threadId,
      closedAt: new Date().toISOString(), finalCommandSequence: parked.participant.control!.commandSequence,
      commands: parked.participant.commands,
    }
    assertNoInferenceRequests()

    phase = 'reject_unrebound_old_release_after_native_startup'
    const invalid = make(releaseB, async () => { assert.fail('invalid request must not materialize') })
    await invalid.boundary.start(t.signal)
    assert.equal(invalid.boundary.isReady(), true)
    const beforeInvalid = invalid.boundary.methods.length
    await assert.rejects(invalid.boundary.recoverManagedParticipant(started.threadId, request, t.signal), error => {
      assert.ok(error instanceof ManagedParticipantRecoveryPreflightError)
      assert.deepEqual(boundaryErrorLogFields(error), { error_class: 'ManagedParticipantRecoveryPreflightError',
        recovery_stage: 'request_validation', recovery_code: 'instruction_authority_outside_readonly_roots',
        native_submission_started: false })
      return true
    })
    assert.deepEqual(invalid.boundary.methods.slice(beforeInvalid), [])
    assert.equal(invalid.threadId, null)
    await close(invalid)
    assertNoInferenceRequests()

    phase = 'rebind_and_recover_original_goal'
    const commonB = path.join(releaseB, INSTRUCTIONS, 'AGENTS.md')
    const currentMarker = 'Current selected release instruction: use one organic helper generation.'
    fs.chmodSync(commonB, 0o600)
    fs.appendFileSync(commonB, '\n' + currentMarker + '\n')
    fs.chmodSync(commonB, 0o400)
    const rebound = effectiveParticipantInstructions(request, 'role1', releaseB)
    assert.notEqual(rebound, request)
    assert.deepEqual(request, originalRequest)
    assert.deepEqual(rebound, { ...request,
      instructionHierarchy: resolveParticipantInstructions(releaseB, 'role1').instructionHierarchy })
    const recovered = make(releaseB, async identity => {
      assert.equal(identity.activation, 'recover')
      assert.equal(identity.threadId, started.threadId)
      assert.equal(identity.executionId, started.executionId)
      assert.notEqual(identity.custodyId, oldCustodyId)
      const held = await recovered.boundary.readManagedParticipantState(identity.threadId, t.signal)
      assertHeld(held)
      assert.equal(held.commandCoverage, 'recovered_partial')
      assert.deepEqual(held.goal, originalGoal)
      recovered.boundary.restoreClosedManagedCustody(identity.threadId, [proof], oldCustodyId)
    })
    const result = await recovered.boundary.recoverManagedParticipant(started.threadId, rebound, t.signal)
    assertHeld(result)
    assert.equal(result.commandCoverage, 'closed_custody')
    assert.deepEqual(result.goal, originalGoal)
    assert.equal(result.goal!.objective.includes(note), false)
    assert.equal(recovered.boundary.resumeInstructions.some(instructions => instructions.includes(note)), false)
    assert.equal(recovered.boundary.resumeInstructions.length, 1)
    assert.ok(recovered.boundary.resumeInstructions[0]!.includes(currentMarker))
    assert.ok(recovered.boundary.resumeInstructions[0]!.includes('One organic helper generation per participant'))
    assert.deepEqual(await history(recovered.boundary, started.threadId, t.signal), originalHistory)
    phase = 'verify_recovered_retained_context'
    assert.equal(await recovered.boundary.fixtureRolloutPath(started.threadId), rolloutPath)
    assert.deepEqual(fixtureContextSnapshot(rolloutPath, codexHome, started.threadId, firstOpening), originalContext)
    assert.equal(recovered.boundary.methods.filter(method => method === 'thread/resume').length, 1)
    assert.ok(recovered.boundary.methods.indexOf('thread/read') < recovered.boundary.methods.indexOf('thread/goal/get'))
    assert.ok(recovered.boundary.methods.indexOf('thread/goal/get') < recovered.boundary.methods.indexOf('thread/resume'))
    assert.equal(recovered.boundary.methods.some(method =>
      ['thread/start', 'thread/inject_items', 'thread/goal/set', 'thread/goal/clear', 'thread/archive', 'turn/start', 'turn/interrupt'].includes(method)), false)
    assert.equal(recovered.boundary.actions.includes('release'), false)
    assertNoInferenceRequests()
    const recoveredPark = await recovered.boundary.parkManagedParticipant(started.threadId, 'operator_stop')
    assert.equal(recoveredPark.state, 'parked')
    await close(recovered)
    const recoveredProof: ManagedParticipantClosedCustody = {
      executionId: started.executionId, nativeThreadId: started.threadId,
      custodyId: recoveredPark.participant.control!.custodyId, closedAt: new Date().toISOString(),
      finalCommandSequence: recoveredPark.participant.control!.commandSequence, commands: recoveredPark.participant.commands,
    }
    assert.deepEqual(fixtureContextSnapshot(rolloutPath, codexHome, started.threadId, firstOpening), originalContext)
    assertNoInferenceRequests()
    assert.equal(scriptedRequests, 0)

    phase = 'correct_original_stopped_goal'
    const replacement = 'Pursue the current Mission purpose and the duties of its current Role1 responsibility.'
    const correction = make(releaseB, async () => assert.fail('cold correction materialized a Session'))
    const updated = await correction.boundary.reconcileStoppedParticipantGoalObjective(started.threadId, rebound, replacement, t.signal)
    assert.ok(originalGoal)
    assert.deepEqual(updated, { ...originalGoal, objective: replacement, updatedAt: updated.updatedAt })
    assert.equal(correction.boundary.methods.filter(method => method === 'thread/goal/set').length, 1)
    assert.equal(correction.boundary.methods.includes('thread/resume'), false)
    await close(correction)
    const correctedRecovery = make(releaseB, async identity => {
      assert.equal(identity.activation, 'recover')
      assert.equal(identity.threadId, started.threadId)
      assert.equal(identity.executionId, started.executionId)
      correctedRecovery.boundary.restoreClosedManagedCustody(identity.threadId, [proof, recoveredProof], recoveredProof.custodyId)
    })
    assert.deepEqual(await correctedRecovery.boundary.reconcileStoppedParticipantGoalObjective(started.threadId, rebound, replacement, t.signal), updated)
    const correctedState = await correctedRecovery.boundary.recoverManagedParticipant(started.threadId, { ...rebound, objective: replacement }, t.signal)
    assertHeld(correctedState)
    assert.deepEqual(correctedState.goal, updated)
    assert.equal(correctedState.commandCoverage, 'closed_custody')
    assert.equal(correctedRecovery.boundary.methods.includes('thread/goal/set'), false)
    assert.deepEqual(await history(correctedRecovery.boundary, started.threadId, t.signal), originalHistory)
    assert.deepEqual(fixtureContextSnapshot(rolloutPath, codexHome, started.threadId, firstOpening), originalContext)
    assert.equal(correctedRecovery.boundary.actions.includes('release'), false)
    const correctedPark = await correctedRecovery.boundary.parkManagedParticipant(started.threadId, 'operator_stop')
    assert.equal(correctedPark.state, 'parked')
    await close(correctedRecovery)
    assertNoInferenceRequests()
    assert.equal(scriptedRequests, 0)

    // Direct cold resume may append the ordinary opening. Park at its materialization
    // callback to exercise that path without starting cognition during this check.
    phase = 'direct_cold_resume_of_one_time_opening'
    const lastProof: ManagedParticipantClosedCustody = {
      executionId: started.executionId, nativeThreadId: started.threadId, closedAt: new Date().toISOString(),
      custodyId: correctedPark.participant.control!.custodyId, finalCommandSequence: 0, commands: [],
    }
    const direct = make(releaseB, async identity => {
      assert.equal(identity.activation, 'resume')
      assert.equal(identity.threadId, started.threadId)
      direct.boundary.restoreClosedManagedCustody(identity.threadId, [proof, recoveredProof, lastProof], lastProof.custodyId)
      assert.equal((await direct.boundary.parkManagedParticipant(identity.threadId, 'operator_stop')).state, 'parked')
    })
    const directIdentity = await direct.boundary.resumeManagedParticipant(started.threadId, { ...rebound, objective: replacement }, t.signal)
    assert.equal(directIdentity.threadId, started.threadId)
    assert.equal(direct.boundary.methods.filter(method => method === 'thread/inject_items').length, 1)
    assert.equal(direct.boundary.resumeInstructions.some(instructions => instructions.includes(note)), false)
    const directPath = await direct.boundary.fixtureRolloutPath(started.threadId)
    fixtureContextSnapshot(directPath, codexHome, started.threadId, firstOpening)
    fixtureContextSnapshot(directPath, codexHome, started.threadId, request.initialContextText!)
    assert.equal(fs.readFileSync(directPath, 'utf8').split(note).length - 1, 1)
    await close(direct)
    assertNoInferenceRequests()

    phase = 'long_assignment_seed_without_goal'
    const longPurpose = 'Preserve every mathematical assumption, scope condition, qualification and unresolved question in this full assignment. '.repeat(50).trimEnd()
    assert.ok(Array.from(longPurpose).length > 5607)
    const carrier = participantGoalObjective(longPurpose, 'fixture-mission', 'fixture-researcher', 'fixture-assignment')
    assert.ok(Array.from(carrier).length <= 4000)
    assert.ok(carrier.includes(createHash('sha256').update(longPurpose).digest('hex')))
    const longContext = 'Credentialless synthetic research assignment; retain its complete original meaning.\nActual assigned purpose:\n'
      + JSON.stringify({ instructions: longPurpose })
    const researcher = resolveParticipantInstructions(releaseB, 'researcher')
    const longRequest: ManagedParticipantRequest = {
      executionId: 'native-long-assignment-recovery', mode: 'goal', objective: longPurpose,
      developerInstructions: researcher.roleInstructions.join('\n\n') + '\nCredentialless synthetic fixture only.\n'
        + participantRuntimeHelperAuthorityText(true),
      instructionHierarchy: researcher.instructionHierarchy, initialContextText: longContext, dynamicTools: [],
    }
    const retainedRequest = structuredClone(longRequest)
    const longWorkspace = path.join(root, 'long-assignment-workspace')
    fs.mkdirSync(longWorkspace, { mode: 0o700 })
    const longSeed = make(releaseB, async identity => {
      assert.equal(identity.activation, 'initial')
      assert.equal(identity.objective, longPurpose)
      const parked = await longSeed.boundary.parkManagedParticipant(identity.threadId, 'operator_stop')
      assert.equal(parked.state, 'parked')
      assertHeld(parked.participant)
      assert.equal(parked.participant.goal, null)
    }, longWorkspace)
    const longIdentity = await longSeed.boundary.startManagedParticipant(longRequest, t.signal)
    const noGoal = await longSeed.boundary.parkManagedParticipant(longIdentity.threadId, 'operator_stop')
    assert.equal(noGoal.state, 'parked')
    assertHeld(noGoal.participant)
    assert.equal(noGoal.participant.goal, null)
    assert.equal(longSeed.boundary.methods.filter(method => method === 'thread/inject_items').length, 1)
    assert.equal(longSeed.boundary.methods.includes('thread/goal/set'), false)
    const longPath = await longSeed.boundary.fixtureRolloutPath(longIdentity.threadId)
    const fullContext = fixtureContextSnapshot(longPath, codexHome, longIdentity.threadId, longContext)
    await close(longSeed)
    const longProof: ManagedParticipantClosedCustody = {
      custodyId: noGoal.participant.control!.custodyId, executionId: longIdentity.executionId, nativeThreadId: longIdentity.threadId,
      closedAt: new Date().toISOString(), finalCommandSequence: noGoal.participant.control!.commandSequence, commands: noGoal.participant.commands,
    }
    assert.deepEqual(fixtureContextSnapshot(longPath, codexHome, longIdentity.threadId, longContext), fullContext)
    phase = 'long_assignment_inert_absent_goal_recovery'
    const activations: string[] = []
    const longRecovered = make(releaseB, async identity => {
      activations.push(identity.activation)
      assert.equal(identity.threadId, longIdentity.threadId)
      assert.equal(identity.executionId, longIdentity.executionId)
      if (identity.activation === 'recover') {
        assert.equal(identity.nativeGoalState, 'absent')
        assert.equal(identity.objective, longPurpose)
        const held = await longRecovered.boundary.readManagedParticipantState(identity.threadId, t.signal)
        assertHeld(held)
        assert.equal(held.goal, null)
        longRecovered.boundary.restoreClosedManagedCustody(identity.threadId, [longProof], longProof.custodyId)
        return { objective: carrier }
      }
      assert.equal(identity.activation, 'resume')
      assert.equal(identity.objective, carrier)
    }, longWorkspace)
    const inert = await longRecovered.boundary.recoverManagedParticipant(longIdentity.threadId, longRequest, t.signal)
    assertHeld(inert)
    assert.equal(inert.goal, null)
    assert.equal(inert.commandCoverage, 'closed_custody')
    assert.deepEqual(longRequest, retainedRequest)
    assert.equal(await longRecovered.boundary.fixtureRolloutPath(longIdentity.threadId), longPath)
    assert.deepEqual(fixtureContextSnapshot(longPath, codexHome, longIdentity.threadId, longContext), fullContext)
    assert.equal(longRecovered.boundary.methods.some(method => ['thread/start', 'thread/inject_items', 'thread/goal/set', 'turn/start'].includes(method)), false)
    assert.equal(longRecovered.boundary.actions.includes('release'), false)
    assert.equal(scriptedRequests, 0)
    assertNoInferenceRequests()

    phase = 'long_assignment_explicit_scripted_activation'
    scriptedHandler = async (httpRequest, response) => {
      assert.equal(httpRequest.method, 'POST')
      assert.equal(httpRequest.url, '/v1/responses')
      assert.equal(httpRequest.headers.authorization, undefined)
      assert.ok(!httpRequest.headers['content-encoding'] || httpRequest.headers['content-encoding'] === 'identity')
      const chunks: Buffer[] = []
      let bytes = 0
      for await (const chunk of httpRequest) {
        bytes += chunk.length
        assert.ok(bytes < 8 * 1024 * 1024)
        chunks.push(Buffer.from(chunk))
      }
      const body = object(JSON.parse(Buffer.concat(chunks).toString('utf8')))
      assert.equal(body.model, MODEL)
      assert.ok(Array.isArray(body.input))
      const texts = body.input.filter((item: unknown) => object(item).type === 'message')
        .flatMap((item: unknown) => Array.isArray(object(item).content) ? object(item).content : [])
        .map((part: unknown) => object(part).text)
      assert.equal(texts.filter((text: unknown) => text === longContext).length, 1)
      const developerTexts = body.input.filter((item: unknown) => object(item).type === 'message'
        && object(item).role === 'developer').flatMap((item: unknown) => object(item).content ?? [])
        .map((part: unknown) => object(part).text).filter((text: unknown): text is string => typeof text === 'string')
      assert.ok(developerTexts.some(text => text.includes('direct organic helpers at depth 1 only')))
      assert.ok(developerTexts.some(text => text.includes('Organic helpers must not spawn or delegate further')))
      assert.ok(developerTexts.some(text => text.includes('compaction, resumption and follow-up do not reset depth')))
      assert.ok(developerTexts.some(text => text.includes('over-depth organic helper exists, stop its work immediately')))
      assert.ok(developerTexts.some(text => text.includes('removal from active work is not deletion of research')))
      // Park the actual native Goal while its one synthetic response is held.
      // Completion is observed only after returning that response, never here.
      const parking = await longRecovered.boundary.parkManagedParticipant(longIdentity.threadId, 'operator_stop')
      assert.equal(parking.participant.control?.held, true)
      assert.equal(parking.participant.goal?.objective, carrier)
      assert.equal(parking.participant.goal?.status, 'paused')
      const id = 'long-assignment-scripted-response'
      const events = [{ type: 'response.created', response: { id } },
        { type: 'response.output_item.done', item: { type: 'message', id: 'long-assignment-result', role: 'assistant',
          content: [{ type: 'output_text', text: 'Synthetic fixture response only; the full original assignment remains retained.' }] } },
        { type: 'response.completed', response: { id, usage: { input_tokens: 0, input_tokens_details: null,
          output_tokens: 0, output_tokens_details: null, total_tokens: 0 } } }]
      const payload = events.map(event => `event: ${event.type}\ndata: ${JSON.stringify(event)}\n\n`).join('')
      response.writeHead(200, { 'Content-Type': 'text/event-stream', 'Content-Length': Buffer.byteLength(payload) })
      response.end(payload)
    }
    await longRecovered.boundary.resumeRepairedCarrier(longIdentity.threadId, { ...longRequest, objective: carrier }, t.signal)
    await until(async () => {
      assertNoInferenceRequests()
      if (scriptedRequests !== 1) return false
      // Native settles the held turn and its paginated history asynchronously.
      // Require the park result and its custody observation at the same cut.
      const parking = await longRecovered.boundary.parkManagedParticipant(longIdentity.threadId, 'operator_stop')
      const state = parking.participant
      if (state.freshness === 'partial' && state.readErrors.length === 1 && state.readErrors[0]!.source === 'thread'
        && state.readErrors[0]!.reason === 'active managed thread and latest turn read do not establish one current turn') return false
      assert.equal(state.freshness, 'fresh')
      assert.deepEqual(state.readErrors, [])
      if (!state.control?.held || state.control.activeInference !== 0 || state.control.admittedTools !== 0
        || state.control.activeOwnerOperations !== 0 || state.pendingOwnerOperations !== 0) return false
      // A real held RegularTask may retain its unfinished turn at admission.
      // Use actual drained custody, not a fabricated turn-completion premise.
      assert.deepEqual(state.control.unresolvedCodeModeExecutions, [])
      assert.deepEqual(state.uncertainInputs, [])
      assert.deepEqual(state.commands, [])
      assert.equal(state.goal?.objective, carrier)
      assert.equal(state.goal?.status, 'paused')
      return parking.state === 'parked'
    })
    assert.deepEqual(activations, ['recover', 'resume'])
    assert.equal(longRecovered.boundary.methods.filter(method => method === 'thread/resume').length, 1)
    assert.equal(longRecovered.boundary.methods.includes('thread/inject_items'), false)
    assert.equal(await longRecovered.boundary.fixtureRolloutPath(longIdentity.threadId), longPath)
    await close(longRecovered)
    const afterActivation = fixtureContextSnapshot(longPath, codexHome, longIdentity.threadId, longContext)
    assert.deepEqual(afterActivation.response_item_sha256.slice(0, fullContext.response_items), fullContext.response_item_sha256)
    assert.equal(afterActivation.initial_context_sha256, fullContext.initial_context_sha256)
    assert.equal(afterActivation.initial_context_occurrences, 1)
    assert.equal(scriptedRequests, 1)
    assertNoInferenceRequests()
    passed = true
    t.diagnostic('Real pinned native Role1 Goal and original Context survived release-path recovery unchanged. An oversized full researcher assignment survived same-thread absent-Goal recovery without activation or replay; separate ordinary resume created its bounded native Goal and delivered the exact full Context to one credentialless scripted loopback response. No external model request was made. Refused native startup WebSocket setups: ' + refusedWebsocketSetups + '.')
  } catch (error) {
    primaryFailure = { phase, causes: failureCauses(error), method_trail: methodTrail(), provider: providerObservation() }
  } finally {
    const cleanupFailures: Array<Record<string, unknown>> = []
    for (const [index, holder] of owned.entries()) {
      if (holder.closed) continue
      try {
        if (holder.threadId && holder.boundary.isReady()) {
          if (passed) {
            const parked = await holder.boundary.parkManagedParticipant(holder.threadId, 'operator_stop')
            assert.equal(parked.state, 'parked')
          } else {
            // Only failed disposable fixture execution receives explicit
            // interruption. It establishes none of the passing close/recovery
            // assertions, which precede this cleanup boundary.
            await holder.boundary.holdManagedParticipant(holder.threadId)
            await holder.boundary.retireManagedParticipant(holder.threadId, { interrupt: true })
          }
        }
        await holder.boundary.stop()
        holder.closed = true
      } catch (error) { cleanupFailures.push({ phase: 'native_cleanup', boundary: index, causes: failureCauses(error) }) }
    }
    if (homeChanged) {
      if (priorHome === undefined) delete process.env.CODEX_HOME
      else process.env.CODEX_HOME = priorHome
    }
    if (server) {
      try {
        for (const socket of upgradeSockets) socket.destroy()
        server.closeAllConnections()
        await new Promise<void>(resolve => server!.close(() => resolve()))
        assertNoInferenceRequests()
      } catch (error) { cleanupFailures.push({ phase: 'provider_cleanup', causes: failureCauses(error) }) }
    }
    // Only this exact disposable subtree is removed, after its successful native
    // children closed. Failed fixture state stays with the selected run evidence.
    if (passed && cleanupFailures.length === 0 && root && owned.every(holder => holder.closed)) {
      try { fs.rmSync(root, { recursive: true }) }
      catch (error) { cleanupFailures.push({ phase: 'disposable_cleanup', causes: failureCauses(error) }) }
    }
    if (primaryFailure !== null || cleanupFailures.length > 0) {
      throw new Error('Credentialless instruction recovery fixture failed: ' + JSON.stringify({
        primary: primaryFailure, cleanup: cleanupFailures, final_method_trail: methodTrail(), provider: providerObservation(),
      }))
    }
  }
})

type FamilyProviderCall = {
  threadId: string; sequence: number; body: Record<string, any>; response: http.ServerResponse; answered: boolean
}

/** Observe the actual protocol without weakening the inert recovery fixture above. */
class InstructionFamilyBoundary extends CodexAppServerBoundary {
  readonly methods: string[] = []
  protected override request(method: string, params: unknown, signal?: AbortSignal, phase?: string): Promise<any> {
    this.methods.push(method)
    return super.request(method, params, signal, phase)
  }

  async compact(threadId: string): Promise<void> {
    await this.request('thread/compact/start', { threadId })
  }

  async originalRollout(threadId: string, codexHome: string, model: string, instructions: string): Promise<string> {
    const reply = object(await this.request('thread/read', { threadId, includeTurns: false }))
    const thread = object(object(reply.result ?? reply).thread)
    assert.equal(thread.id, threadId)
    const rollout = fs.realpathSync(thread.path)
    const sessions = fs.realpathSync(path.join(codexHome, 'sessions'))
    assert.ok(rollout.startsWith(sessions + path.sep))
    const first = object(JSON.parse(fs.readFileSync(rollout, 'utf8').split('\n', 1)[0]!))
    assert.equal(first.type, 'session_meta')
    assert.equal(first.payload.id, threadId)
    assert.deepEqual(first.payload.base_instructions.provenance, { type: 'model', model })
    assert.equal(first.payload.base_instructions.text, instructions)
    return rollout
  }
}

function familyTool(call: FamilyProviderCall, name: string, args: Record<string, string>): Record<string, any> {
  const catalogs = call.body.input.filter((item: Record<string, any>) => item.type === 'additional_tools')
  assert.equal(catalogs.length, 1, 'native Responses Lite request omitted its actual tool catalog')
  const offered = catalogs[0].tools.flatMap((tool: Record<string, any>) => tool.type === 'namespace'
    ? tool.tools.map((nested: Record<string, any>) => ({ namespace: tool.name, spec: nested }))
    : [{ spec: tool }]).filter((tool: Record<string, any>) => tool.spec.type === 'function' && tool.spec.name === name)
  assert.equal(offered.length, 1)
  assert.equal(offered[0].namespace, 'collaboration')
  const schema = offered[0].spec.parameters
  assert.equal(schema.type, 'object')
  assert.equal(schema.additionalProperties, false)
  for (const required of schema.required) assert.ok(Object.hasOwn(args, required))
  for (const [key, value] of Object.entries(args)) {
    assert.equal(schema.properties[key].type, 'string')
    if (schema.properties[key].enum) assert.ok(schema.properties[key].enum.includes(value))
  }
  return { type: 'function_call', namespace: offered[0].namespace, name,
    call_id: `instructions-${name}`, arguments: JSON.stringify(args) }
}

function answerFamily(call: FamilyProviderCall, item: Record<string, any> | string): void {
  assert.equal(call.answered, false)
  assert.equal(call.response.destroyed, false)
  call.answered = true
  const id = randomUUID()
  const output = typeof item === 'string'
    ? { type: 'message', id: randomUUID(), role: 'assistant', content: [{ type: 'output_text', text: item }] } : item
  const events = [{ type: 'response.created', response: { id } }, { type: 'response.output_item.done', item: output },
    { type: 'response.completed', response: { id, usage: { input_tokens: 0, input_tokens_details: null,
      output_tokens: 0, output_tokens_details: null, total_tokens: 0 } } }]
  const bytes = events.map(event => `event: ${event.type}\ndata: ${JSON.stringify(event)}\n\n`).join('')
  call.response.writeHead(200, { 'Content-Type': 'text/event-stream', 'Content-Length': Buffer.byteLength(bytes) })
  call.response.end(bytes)
}

/** 0.169 serializes these previously absent optional fields as null. Every
 * existing field and any newly populated value still participates in equality. */
function assertOriginalNativeItems(actual: ManagedParticipantItemPage['data'], original: ManagedParticipantItemPage['data']): void {
  assert.equal(actual.length, original.length)
  const nullableTimes = ['startedAtMs', 'completedAtMs']
  const compare = actual.map((entry, i) => {
    const row = structuredClone(entry) as Record<string, any>
    const old = original[i]! as Record<string, any>
    for (const [current, prior, fields] of [[row, old, nullableTimes],
      [row.item, old.item, [...nullableTimes, 'model', 'reasoningEffort', 'moderation']]] as const) {
      for (const key of fields) if (current[key] === null && !Object.hasOwn(prior, key)) delete current[key]
    }
    return row
  })
  assert.deepEqual(compare, original)
}

test('interrupted organic helper reaches its original parent once after a native cold restart and only reopens on parent request', {
  skip: process.env.RH_MANAGED_NATIVE_CODEX ? false : 'requires the closed staging managed-native runtime selector',
  timeout: 90_000,
}, async t => {
  const native = requiredPath('RH_MANAGED_NATIVE_CODEX')
  const catalog = requiredPath('RH_MANAGED_NATIVE_MODEL_CATALOG')
  const fixture = requiredPath('RH_MANAGED_NATIVE_FIXTURE_ROOT')
  for (const key of ['OPENAI_API_KEY', 'CODEX_API_KEY', 'OPENAI_ACCESS_TOKEN']) assert.equal(Boolean(process.env[key]), false)
  assert.deepEqual(fs.readdirSync(fixture), [])
  const root = fs.mkdtempSync(path.join(fixture, 'helper-interruption-'))
  const codexHome = path.join(root, 'home'), workspace = path.join(root, 'workspace'), cwd = path.join(root, 'app-server')
  for (const dir of [codexHome, workspace, cwd]) fs.mkdirSync(dir, { mode: 0o700 })
  const priorHome = process.env.CODEX_HOME
  const executionId = 'fixture-recovery', participantId = 'participant.recovery'
  const answer = 'CHECKED_ORIGINAL_HELPER_INPUT'
  const task = 'cold_check'
  const resumed = 'CHECK_REMAINING_TERM_ONLY'
  const calls: FamilyProviderCall[] = []
  let failure: unknown, passed = false, rootId = '', phase = 'setup', closed = 0
  let boundary: InstructionFamilyBoundary | undefined
  const until = async (ready: () => boolean | Promise<boolean>) => {
    const limit = Date.now() + 12_000
    while (!(await ready())) {
      if (failure) throw failure
      t.signal.throwIfAborted()
      assert.ok(Date.now() < limit, 'native fixture stalled while ' + phase)
      await new Promise(resolve => setTimeout(resolve, 10))
    }
  }
  const server = http.createServer((req, res) => {
    void (async () => {
      assert.equal(req.method, 'POST')
      assert.equal(req.url, '/v1/responses')
      assert.equal(req.headers.authorization, undefined)
      const chunks: Buffer[] = []
      for await (const chunk of req) chunks.push(Buffer.from(chunk))
      const body = object(JSON.parse(Buffer.concat(chunks).toString('utf8')))
      const threadId = req.headers['thread-id']
      assert.ok(typeof threadId === 'string' && threadId)
      assert.equal(threadId, body.client_metadata.thread_id)
      assert.equal(body.model, PINNED_MODEL)
      const call = { threadId, sequence: calls.length + 1, body, response: res, answered: false }
      calls.push(call)
      if (calls.length === 1) {
        assert.equal(threadId, rootId)
        answerFamily(call, familyTool(call, 'spawn_agent', { task_name: task, fork_turns: 'none', message: answer }))
      }
    })().catch(error => { failure = error; res.destroy() })
  })
  server.on('upgrade', (_req, socket) => {
    socket.on('error', () => socket.destroy())
    socket.end('HTTP/1.1 426 Upgrade Required\r\nContent-Length: 0\r\nConnection: close\r\n\r\n', () => socket.destroy())
  })
  const request: ManagedParticipantRequest = { executionId, mode: 'goal', objective: 'Check a synthetic helper interruption.',
    developerInstructions: 'Isolated staging exercise.', initialContextText: 'Retain the original assignment.',
    dynamicTools: [], allowInternalHelpers: true, environments: [{ environmentId: 'local', cwd: workspace }],
    selectedCapabilities: { localRoots: [], mcpServers: [], apps: [], browser: null } }
  const proofs: ParticipantClosedNativeCustody[] = []
  let presentation: string | undefined
  const make = () => new InstructionFamilyBoundary(native, workspace, { restartOnUnexpectedExit: false,
    goalPolicy: { permissionProfileId: 'helper-return-fixture', expectedCliVersion: PINNED_CODEX_CLI_VERSION, expectedModelProvider: 'openai',
      expectedModel: PINNED_MODEL, reasoningEffort: 'persistent', organicHelperReasoningEffort: 'persistent', modelCatalogPath: catalog,
      appServerCwd: cwd, protectedRoot: codexHome, readOnlyRoots: [path.dirname(catalog), path.dirname(native)], networkAccess: false },
    trustedMcpServerIds: [], trustedAppIds: [], onGoalTermination: async () => undefined, onMissionFence: async () => undefined,
    onManagedParticipantIdentityMaterialized: async identity => {
      if (identity.activation === 'initial') rootId = identity.threadId
      assert.equal(identity.threadId, rootId)
      if (identity.activation === 'recover') {
        const held = await boundary!.readManagedParticipantState(rootId)
        assert.equal(held.control!.held, true)
        assert.equal(held.internalHelpers![0]!.threadId, proofs[1]!.nativeThreadId)
        for (const proof of proofs) boundary!.restoreClosedManagedCustody(proof.nativeThreadId, [proof], proof.custodyId)
      }
    },
    onManagedParticipantBeforeRelease: async identity => {
      if (!presentation) return
      assert.equal(identity.threadId, rootId)
      assert.equal(calls.length, 3, 'no model request until parent admission actually reopens')
      for (let attempt = 0; attempt < 2; attempt++) {
        const operations = new ParticipantOperationCustody(path.join(root, 'operations'))
        await deliverHeldHelperRecovery({ boundary: boundary!, operations,
          binding: { participantId, executionId, nativeThreadId: rootId } }, proofs[0]!.custodyId, presentation)
      }
      assert.equal(calls.length, 3)
    },
    onExecutionObservation: event => { if (event.source_method === 'core/native_process/close') closed++ },
  })
  try {
    await new Promise<void>((resolve, reject) => { server.once('error', reject); server.listen(0, '127.0.0.1', resolve) })
    const address = server.address()
    assert.ok(address && typeof address !== 'string')
    fs.writeFileSync(path.join(codexHome, 'config.toml'), ['model = "' + PINNED_MODEL + '"', 'model_provider = "openai"',
      'cli_auth_credentials_store = "file"', 'project_root_markers = []', 'openai_base_url = "http://127.0.0.1:' + address.port + '/v1"', ''].join('\n'))
    process.env.CODEX_HOME = codexHome
    phase = 'creating the native family'
    boundary = make()
    await boundary.startManagedParticipant(request, t.signal)
    await until(() => calls.length >= 3)
    const child = calls.find(call => call.threadId !== rootId)!
    const parent = calls.find(call => call.threadId === rootId && !call.answered)!
    assert.ok(parent && child)
    // Holding admission can precede publication of the final turn. Wait for
    // one coherent family snapshot, including the deliberately unfinished
    // child on the first close, before asking the physical guard to close.
    const parkFamily = async (unfinished: boolean): Promise<ManagedParticipantState> => {
      let parked: ManagedParticipantState | undefined
      await until(async () => {
        const park = await boundary!.parkManagedParticipant(rootId, 'operator_stop')
        const state = park.participant, helper = state.internalHelpers?.[0]
        if (park.state !== 'parked' || state.goal?.status !== 'paused'
          || state.internalHelpers?.length !== 1 || helper?.threadId !== child.threadId
          || ![state, helper].every(member => member.freshness === 'fresh' && member.control?.held === true
            && member.control.activeInference === 0 && member.control.admittedTools === 0
            && member.control.activeOwnerOperations === 0 && member.pendingOwnerOperations === 0)) return false
        const completed = (member: ManagedParticipantState) => member.activeTurnId === null
          && member.latestTurn?.status === 'completed' && member.control?.waitingInference === 0
        if (!completed(state)) return false
        if (unfinished ? (helper.latestTurn?.status !== 'inProgress' || helper.activeTurnId !== helper.latestTurn.id
          || !helper.control?.waitingInference) : !completed(helper)) return false
        parked = state
        return true
      })
      assert.ok(parked)
      return parked
    }
    phase = 'parking an unfinished helper'
    await boundary.parkManagedParticipant(rootId, 'operator_stop')
    answerFamily(parent, 'Original root reaching a stop.')
    answerFamily(child, familyTool(child, 'send_message', { target: '/root', message: 'Partial result before the pause.' }))
    const original = await parkFamily(true), helper = original.internalHelpers![0]!
    assert.equal(helper.threadId, child.threadId)
    assert.equal(helper.latestTurn?.status, 'inProgress')
    assert.equal(helper.activeTurnId, helper.latestTurn!.id)
    assert.equal(calls.length, 3)
    await boundary.stop()
    await until(() => closed === 1)
    for (const member of [original, helper]) {
      assert.deepEqual(member.commands, [])
      proofs.push({ nativeThreadId: member.threadId, executionId, custodyId: member.control!.custodyId,
        commands: [], finalCommandSequence: member.control!.commandSequence, closedAt: new Date().toISOString() })
    }
    const oldRoot = proofs[0]!, oldChild = proofs[1]!
    const execution: ParticipantExecutionRecord = { executionId, participantId, nativeThreadId: rootId, nativeCustodyId: oldRoot.custodyId,
      nativeCodeModeCollections: {}, closedNativeCustodies: { [oldRoot.custodyId]: oldRoot }, request,
      nativeHelpers: { [child.threadId]: { nativeThreadId: child.threadId, parentThreadId: rootId, nativeCustodyId: oldChild.custodyId,
        nativeCodeModeCollections: {}, closedNativeCustodies: { [oldChild.custodyId]: oldChild } } },
      lastNativeState: { state: 'parked', participant: original }, role: 'researcher', workspaceRoot: workspace, phase: 'suspended',
      launchId: 'fixture-launch', dispatchId: 'fixture-dispatch', responsibilityId: 'fixture-scope', assignmentId: 'fixture-assignment',
      originalOperationId: 'fixture-operation', dispatchRequest: {}, formalGrant: null, observationIncarnations: [], openingPortions: [],
      disposition: 'continue', failure: null, createdAt: original.observedAt, updatedAt: original.observedAt }
    phase = 'recovering the original turn'
    boundary = make()
    const recovered = await boundary.recoverManagedParticipant(rootId, request, t.signal)
    assert.equal(recovered.control!.held, true)
    assert.equal(recovered.internalHelpers?.length, 1)
    const fresh = recovered.internalHelpers![0]!
    assert.equal(fresh.threadId, child.threadId)
    assert.equal(fresh.latestTurn?.id, helper.activeTurnId)
    assert.equal(fresh.latestTurn?.status, 'interrupted')
    const pending = parkedDirectHelpers(execution, recovered.control!.custodyId)
    assert.ok(pending)
    execution.parkedHelperTurns = [pending]
    execution.nativeCustodyId = recovered.control!.custodyId
    execution.nativeHelpers![child.threadId]!.nativeCustodyId = fresh.control!.custodyId
    phase = 'settling the restored child Session'
    await until(async () => (await boundary!.readManagedParticipantState(child.threadId)).control?.helperRetirementEligible === true)
    const receipt = await boundary.retireManagedHelper(rootId, { helperThreadId: child.threadId, expectedCustodyId: fresh.control!.custodyId,
      operationId: randomUUID() })
    assert.equal(receipt.closed, true)
    const closure = { executionId, nativeThreadId: child.threadId, custodyId: receipt.custodyId, closedAt: new Date().toISOString(),
      commands: [], finalCommandSequence: receipt.finalCommandSequence }
    boundary.restoreClosedManagedCustody(child.threadId, [closure])
    execution.nativeHelpers![child.threadId]!.closedNativeCustodies[receipt.custodyId] = closure
    const held = await boundary.readManagedParticipantState(rootId)
    assert.equal(held.internalHelpers![0]!.lifecycle, 'retired')
    const due = interruptedDirectHelpers(execution, held, pending)
    assert.deepEqual(due, [{ thread_id: child.threadId, turn_id: helper.activeTurnId, agent_path: '/root/' + task }])
    presentation = helperRecoveryText(rootId, due)
    phase = 'examining the first parent request'
    await boundary.resumeManagedParticipant(rootId, request, t.signal)
    await until(() => calls.length >= 4)
    assert.equal(calls[3]!.threadId, rootId)
    const notices = (body: Record<string, any>) => body.input.filter((item: Record<string, any>) =>
      item.type === 'message' && item.content.some((part: Record<string, any>) => part.text === presentation))
    assert.deepEqual(notices(calls[3]!.body).map((item: Record<string, any>) => item.role), ['user'])
    assert.equal(calls.length, 4)
    phase = 'resuming only the selected original helper'
    answerFamily(calls[3]!, familyTool(calls[3]!, 'followup_task', { target: due[0]!.agent_path!, message: resumed }))
    await until(() => calls.length >= 6)
    const continuing = calls.slice(4).find(call => call.threadId === child.threadId)
    assert.ok(continuing)
    assert.ok(JSON.stringify(continuing.body.input).includes(answer))
    assert.ok(JSON.stringify(continuing.body.input).includes(resumed))
    assert.equal(notices(continuing.body).length, 0)
    assert.equal(calls.filter(call => call.threadId === child.threadId).length, 2)
    phase = 'settling the fixture'
    await boundary.parkManagedParticipant(rootId, 'operator_stop')
    for (const call of calls) if (!call.answered) answerFamily(call, 'Finished this staging check.')
    await parkFamily(false)
    await boundary.stop()
    await until(() => closed === 2)
    if (failure) throw failure
    passed = true
    t.diagnostic(JSON.stringify({ cold_restart: true, held_root_presentations: 1, retired_interrupted_turn: true, original_thread_reopened: true,
      automatic_helper_calls: 0, owner_requests: calls.length, external_inference: false }))
  } catch (error) {
    throw new Error('Private helper interruption fixture failed ' + JSON.stringify({ phase, requests: calls.length, causes: failureCauses(error) }))
  } finally {
    try {
      if (boundary?.isReady()) {
        if (rootId) await boundary.retireManagedParticipant(rootId, { interrupt: true })
        await boundary.stop()
      }
    } finally {
      if (priorHome === undefined) delete process.env.CODEX_HOME
      else process.env.CODEX_HOME = priorHome
      server.closeAllConnections()
      if (server.listening) await new Promise<void>(resolve => server.close(() => resolve()))
      if (passed) fs.rmSync(root, { recursive: true })
    }
  }
})

test('first native requests after held recovery carry complete current Role1 instructions for the retained root and organic helper', {
  skip: process.env.RH_MANAGED_NATIVE_CODEX ? false : 'requires the closed staging managed-native runtime selector',
  timeout: 90_000,
}, async t => {
  let phase = 'setup'
  let root: string | null = null
  let server: http.Server | null = null
  let boundary: InstructionFamilyBoundary | null = null
  let identity: ManagedParticipantMaterializedIdentity | null = null
  let priorHome: string | undefined
  let homeChanged = false
  let failure: unknown = null
  let passed = false
  let physicallyClosed = 0
  let rootId = ''
  let childId = ''
  let currentPolicyText = ''
  let currentDeveloperInstructions = ''
  const revisedMission = { handle: 'mission:fixture@2', purpose: { objective: 'Preserve usable scientific understanding.',
    proof_standard: 'A rigorous computation may supply an independently checkable counterexample.',
    non_goals: ['Treating a finite positive prefix as a universal proof.'],
    closeout_conditions: { strategy_mission_continuation: 'closeout', semantic_effect: 'Record the admitted result.' } } }
  const calls: FamilyProviderCall[] = []
  const counts = new Map<string, number>()
  const firstUpdated = new Set<string>()
  const usageDispatched = new Set<string>()
  const usageObserved = new Set<string>()
  const originalPolicyIds = new Set<string>()
  const sockets = new Set<Duplex>()
  const histories = new Map<string, ManagedParticipantItemPage['data']>()
  const originalRollouts = new Map<string, Buffer>()
  const closedProofs = new Map<string, ManagedParticipantClosedCustody>()
  const rootContext = 'RETAINED_INSTRUCTION_ROOT_SCIENTIFIC_CONTEXT'
  const childAssignment = 'RETAINED_INSTRUCTION_CHILD_ORIGINAL_ASSIGNMENT'
  const until = async (predicate: () => boolean | Promise<boolean>): Promise<void> => {
    const deadline = Date.now() + 10_000
    while (!await predicate()) {
      if (failure) throw failure
      t.signal.throwIfAborted()
      assert.ok(Date.now() < deadline, 'bounded instruction family fixture did not settle')
      await new Promise(resolve => setTimeout(resolve, 10))
    }
  }
  const settled = async (): Promise<boolean> => {
    const state = await boundary!.readManagedParticipantState(rootId)
    return state.freshness === 'fresh' && state.control?.held === true
      && [state, ...(state.internalHelpers ?? [])].every(member => member.freshness === 'fresh'
        && member.activeTurnId === null && member.control?.held === true && member.control.activeInference === 0
        && member.control.admittedTools === 0 && member.control.waitingInference === 0
        && member.control.activeOwnerOperations === 0 && member.pendingOwnerOperations === 0)
  }
  try {
    assert.equal(process.platform, 'linux')
    for (const key of ['OPENAI_API_KEY', 'CODEX_API_KEY', 'OPENAI_ACCESS_TOKEN']) assert.equal(Boolean(process.env[key]), false)
    const native = requiredPath('RH_MANAGED_NATIVE_CODEX')
    const catalog = requiredPath('RH_MANAGED_NATIVE_MODEL_CATALOG')
    const parent = requiredPath('RH_MANAGED_NATIVE_FIXTURE_ROOT')
    assert.deepEqual(fs.readdirSync(parent), [])
    assert.ok(fs.statSync(native).isFile() && fs.statSync(path.join(path.dirname(native), 'codex-code-mode-host')).isFile())
    const repo = fs.realpathSync(path.resolve(path.dirname(catalog), '../../../../..'))
    // The installed case uses the two sealed products exactly as built. The
    // original synthetic carrier/profile-change case stays independently runnable.
    const installed = process.env.VM_RH_TEST_INSTALLED_CALCULATION === '1'
    const previous = installed || process.env.RH_MANAGED_NATIVE_PREDECESSOR_RELEASE
      ? requiredPath('RH_MANAGED_NATIVE_PREDECESSOR_RELEASE') : null
    const effort = installed ? 'persistent' as const : 'ultra' as const
    const wireEffort = installed ? 'disabled' : 'xhigh'
    assert.equal(catalog, path.join(repo, installed ? PINNED_MODEL_CATALOG_RELATIVE_PATH : CATALOG))
    const selectedRuntime = { native, catalog, model: installed ? PINNED_MODEL : MODEL,
      version: installed ? PINNED_CODEX_CLI_VERSION : CLI_VERSION }
    let seedRuntime = selectedRuntime
    if (previous) {
      const { profile } = readReleaseModelRuntimeProfile(previous)
      seedRuntime = {
        native: path.join(previous, RELEASE_CODEX_CLI_RELATIVE_PATH),
        catalog: path.join(previous, profile.catalog_relative_path),
        model: profile.model,
        version: profile.native_cli_version,
      }
      if (installed) {
        assert.equal(process.env.VM_RH_CALCULATION_ROOT, undefined)
        assert.notEqual(previous, repo)
        assert.equal(path.dirname(previous), path.dirname(repo))
        const current = readReleaseModelRuntimeProfile(repo)
        assert.equal(current.native_runtime.cli_path, native)
        assert.equal(current.catalog.path, catalog)
        // A patch upgrade keeps the model and instructions but seeds the
        // family on the separately selected, receipt-verified predecessor.
        assert.equal(profile.native_cli_version, process.env.RH_MANAGED_NATIVE_PREDECESSOR_VERSION ?? selectedRuntime.version)
        assert.equal(current.profile.native_cli_version, selectedRuntime.version)
        for (const selection of [profile, current.profile]) {
          assert.equal(selection.provider, 'openai')
          assert.equal(selection.model, selectedRuntime.model)
          assert.equal(selection.reasoning_effort, effort)
          assert.equal(selection.helper_reasoning_effort ?? selection.reasoning_effort, effort)
        }
      } else {
        assert.notEqual(seedRuntime.version, selectedRuntime.version)
        assert.notEqual(seedRuntime.model, selectedRuntime.model)
      }
    }
    const sameProfile = installed || seedRuntime === selectedRuntime
    const deployment = installed ? CalculationDeployment.selected(repo) : null
    const kit = path.join(repo, 'native/research-calculation')
    const expectedPin = installed ? 'sha256:' + createHash('sha256')
      .update(fs.readFileSync(path.join(kit, 'manifest.json'))).digest('hex') : null
    const sdk = path.join(repo, 'native/research-sdk/sdk.json')
    const nativeSdk = installed && fs.existsSync(sdk)
      ? 'sha256:' + createHash('sha256').update(fs.readFileSync(sdk)).digest('hex') : null
    const engineering = { guide: path.join(kit, 'engineering/README.md'), nativeSdk,
      ...(nativeSdk ? { expressionCpu: path.join(kit, 'engineering/expression_cpu.md') } : {}) }
    const baseInstructions = (runtime: typeof selectedRuntime): string => {
      const models = object(JSON.parse(fs.readFileSync(runtime.catalog, 'utf8'))).models
      const entries = models.filter((model: Record<string, any>) => model.slug === runtime.model)
      assert.equal(entries.length, 1)
      const text = entries[0].model_messages.instructions_template
      assert.ok(typeof text === 'string' && text.length > 0)
      return text
    }
    const originalModelBase = baseInstructions(seedRuntime)
    const currentModelBase = baseInstructions(selectedRuntime)
    if (sameProfile) assert.equal(originalModelBase, currentModelBase)
    else assert.notEqual(originalModelBase, currentModelBase)
    root = fs.mkdtempSync(path.join(parent, 'instruction-family-'))
    const codexHome = path.join(root, 'codex-home')
    const workspace = path.join(root, 'participant-workspace')
    const appServerCwd = path.join(root, 'app-server')
    const releaseA = installed ? previous! : path.join(root, 'release-a')
    const releaseB = installed ? repo : path.join(root, 'release-b')
    const commonSource = path.join(INSTRUCTIONS, 'AGENTS.md')
    const selectedCommon = fs.readFileSync(path.join(repo, commonSource), 'utf8')
    const compute = selectedCommon.split('\n\n').find(paragraph => paragraph.includes('rh_mission_calculation')
      && paragraph.includes('{"action":"usage"}'))
    if (installed) assert.ok(compute, 'current guidance must explain how to discover installed operations')
    const currentChoices = installed ? ['computational engineering', 'calculationTools.engineering',
      'managed.guides.assistance', 'what blocks it', 'interrupted_helpers', 'artifact_handle', 'SIGTERM',
      '"operation":"pack_files"', 'carry it through', 'actions `read` and `continuation`'].map(cue => {
      const paragraph = selectedCommon.split('\n\n').find(text => text.includes(cue))
      assert.ok(paragraph, 'current worker guidance missing ' + cue)
      return paragraph
    }) : []
    const shellWait = selectedCommon.split('\n\n').find(paragraph => paragraph.includes('on `tools.exec_command`'))
    assert.ok(shellWait, 'selected common guidance must identify the shell command wait')
    assert.ok(shellWait.includes('omit `yield_time_ms`') && shellWait.includes('independent work')
      && shellWait.includes('`tools.write_stdin`'), 'selected common guidance must cover the foreground wait, early return and collection')
    for (const directory of [codexHome, workspace, appServerCwd]) fs.mkdirSync(directory, { mode: 0o700 })
    if (!installed) for (const relative of [commonSource, path.join(INSTRUCTIONS, 'executive', 'AGENTS.md'),
      path.join(INSTRUCTIONS, 'executive', 'role1', 'AGENTS.md')]) {
      const original = path.join(repo, relative)
      assert.ok(fs.lstatSync(original).isFile() && !fs.lstatSync(original).isSymbolicLink())
      for (const release of [releaseA, releaseB]) {
        const destination = path.join(release, relative)
        fs.mkdirSync(path.dirname(destination), { recursive: true, mode: 0o700 })
        const content = relative === commonSource && release === releaseA
          ? selectedCommon.replace(shellWait, '') : fs.readFileSync(original)
        fs.writeFileSync(destination, content, { flag: 'wx', mode: 0o400 })
      }
    }
    if (!installed) for (const [runtime, release] of [[seedRuntime, releaseA], [selectedRuntime, releaseB]] as const) {
      const destination = path.join(release, path.basename(runtime.catalog))
      fs.copyFileSync(runtime.catalog, destination, fs.constants.COPYFILE_EXCL)
      fs.chmodSync(destination, 0o400)
    }
    const originalAssignment = 'Credentialless instruction-delivery fixture; continue only until explicitly parked.'
    const revisedAssignment = 'Resume the same instruction-delivery fixture with its revised scoped assignment.'
    const runtimeSelection = { expectedModelProvider: 'openai', expectedModel: selectedRuntime.model,
      reasoningEffort: effort, helperReasoningEffort: effort, ...(installed ? { projectId: BSD_PROJECT_ID } : {}) } as const
    const opening = resolveParticipantInstructions(releaseA, 'role1', runtimeSelection.projectId)
    const originalRequest = effectiveParticipantModelRequest({
      executionId: 'retained-instruction-family', mode: 'goal',
      objective: originalAssignment,
      developerInstructions: [...opening.roleInstructions, 'Isolated scripted engineering fixture.'].join('\n'),
      instructionHierarchy: opening.instructionHierarchy,
      initialContextText: rootContext, allowInternalHelpers: true,
      // Exercise the retained read capability without granting this scripted
      // provider command launch, registration or other Mission operations.
      dynamicTools: installed ? [{ type: 'function', name: 'rh_mission_calculation', description: 'Begin with action=usage.',
        inputSchema: { type: 'object', properties: { action: { enum: ['usage'] } },
          required: ['action'], additionalProperties: false } }] : [],
      environments: [{ environmentId: 'local', cwd: workspace }],
      selectedCapabilities: { localRoots: [], mcpServers: [], apps: [], browser: null },
    }, { ...runtimeSelection, expectedModel: seedRuntime.model }, originalAssignment)
    const originalRequestBytes = JSON.stringify(originalRequest)
    const originalDeveloperInstructions = resolveGoalEpochInstructions(originalRequest, [releaseA]).developerInstructions
    const operations = new ParticipantOperationCustody(path.join(root, 'policy-operations'))
    const originalPolicy = { ...runtimeSelection, expectedModel: seedRuntime.model, assignmentInstructions: originalAssignment,
      policyRevision: 'fixture-mission@1:unchanged-mission-selection', allowInternalHelpers: true,
      developerInstructions: originalDeveloperInstructions } as const
    server = http.createServer((request, response) => {
      void (async () => {
        assert.equal(request.method, 'POST')
        assert.equal(request.url, '/v1/responses')
        assert.equal(request.headers.authorization, undefined)
        const chunks: Buffer[] = []
        let size = 0
        for await (const chunk of request) {
          size += chunk.length
          assert.ok(size < 8 * 1024 * 1024)
          chunks.push(Buffer.from(chunk))
        }
        const body = object(JSON.parse(Buffer.concat(chunks).toString('utf8')))
        const threadId = request.headers['thread-id']
        assert.equal(typeof threadId, 'string')
        assert.equal(body.client_metadata?.thread_id, threadId)
        assert.equal(body.model, phase === 'seed_original_family' ? seedRuntime.model : selectedRuntime.model)
        assert.equal(body.reasoning?.effort, wireEffort, 'requested effort must retain its pinned explicit native mapping')
        if (phase !== 'seed_original_family') assert.equal(body.reasoning?.summary, 'auto',
          'the original root and recovered helper must both request public summaries on their next turn')
        assert.ok(identity && threadId)
        const sequence = (counts.get(threadId as string) ?? 0) + 1
        counts.set(threadId as string, sequence)
        const call: FamilyProviderCall = { threadId: threadId as string, sequence, body, response, answered: false }
        calls.push(call)
        fs.writeFileSync(path.join(root!, `request-${calls.length}.json`), JSON.stringify({ phase, thread_id: threadId, body }),
          { flag: 'wx', mode: 0o600 })
        if (phase === 'seed_original_family') {
          const developerText = body.input.filter((item: Record<string, any>) => item.type === 'message' && item.role === 'developer')
            .map((item: Record<string, any>) => item.content.map((part: Record<string, any>) => part.text ?? '').join('\n')).join('\n')
          assert.equal(developerText.split(originalDeveloperInstructions).length - 1, 1,
            'first root and fork-none requests must each contain one complete copy of the configured instructions')
          const discovery = installed ? compute! : shellWait
          assert.equal(developerText.includes(discovery), originalDeveloperInstructions.includes(discovery),
            'the original family receives exactly the preceding release’s guidance, including any existing discovery')
          for (const body of currentChoices) assert.equal(developerText.includes(body), originalDeveloperInstructions.includes(body),
            'an original root or fork-none helper must receive only its release guidance')
          if (threadId === rootId && sameProfile) {
            assert.ok(developerText.includes(originalPolicy.policyRevision), 'fresh root must also receive the checked runtime policy')
            const seedPolicy = body.input.filter((item: Record<string, any>) => item.type === 'message' && item.role === 'developer'
              && item.content.some((part: Record<string, any>) => part.text?.startsWith('<rh_current_runtime_policy>')))
            assert.equal(seedPolicy.length, 1)
            assert.equal(typeof seedPolicy[0].id, 'string')
            originalPolicyIds.add(seedPolicy[0].id)
          }
          if (threadId === rootId) {
            assert.ok(sequence <= 2)
            if (sequence === 1) answerFamily(call, familyTool(call, 'spawn_agent', {
              task_name: 'instruction_child', message: childAssignment, fork_turns: 'none',
            }))
          } else {
            assert.equal(childId === '' || childId === threadId, true)
            childId = threadId as string
            assert.equal(sequence, 1)
            const state = await boundary!.readManagedParticipantState(rootId)
            assert.ok(state.internalHelpers?.some(member => member.threadId === childId))
            assert.equal(JSON.stringify(body).includes(rootContext), false, 'fork-none child copied parent scientific history')
          }
          return
        }
        assert.equal(phase, 'first_updated_requests', 'inference escaped the held recovery boundary')
        assert.ok(threadId === rootId || threadId === childId, 'recovery created a replacement native participant')
        const first = threadId === rootId ? 3 : 2
        assert.ok(sequence <= (threadId === rootId ? 4 : 2) + Number(installed))
        const developerMessages = body.input.filter((item: Record<string, any>) => item.type === 'message' && item.role === 'developer')
          .map((item: Record<string, any>) => item.content.map((part: Record<string, any>) => part.text ?? '').join('\n'))
        assert.ok(developerMessages.some((text: string) => text.includes(currentModelBase)),
          'retained request omitted the complete selected catalog model instructions at developer authority')
        assert.equal(developerMessages.join('\n').split(currentDeveloperInstructions).length - 1, 1,
          'first recovered root/helper request must contain one full copy of the exact selected configuration')
        assert.equal(currentDeveloperInstructions.split(shellWait).length, 2,
          'the retained root and organic helper must receive the new shell wait choices in their current developer instructions')
        if (installed) {
          assert.equal(currentDeveloperInstructions.split(compute!).length, 2)
          assert.ok(developerMessages.some((text: string) => text.includes(compute!)))
          for (const body of currentChoices) {
            assert.ok(currentDeveloperInstructions.includes(body))
            assert.ok(developerMessages.some((text: string) => text.includes(body)),
              'retained root or helper request omitted current computation, sharing or recovery guidance')
          }
        }
        const equivalentPolicy = currentPolicyText.replace(currentDeveloperInstructions,
          'Use the identical developer instructions already supplied above.')
        // The previous receipt remains in history. If only the role body changed,
        // a reference to the former body can share the same surrounding text.
        const policyMessages = body.input.filter((item: Record<string, any>) => item.type === 'message' && item.role === 'developer'
          && !originalPolicyIds.has(item.id) && item.content.some((part: Record<string, any>) =>
            part.text === currentPolicyText || part.text === equivalentPolicy))
        assert.equal(policyMessages.length, 1, 'first retained request must carry one new current policy at developer authority')
        const purposeBody = JSON.stringify({ mission: revisedMission.handle, purpose: revisedMission.purpose })
        const purposeInputs = body.input.filter((item: Record<string, any>) => item.type === 'message' &&
          item.content.some((part: Record<string, any>) => part.text?.includes(purposeBody)))
        assert.deepEqual(purposeInputs.map((item: Record<string, any>) => item.role), threadId === rootId ? ['user'] : [],
          'changed Mission purpose must reach only the original executive, once as owner data')
        const policyIndex = body.input.indexOf(policyMessages[0])
        assert.equal(body.input.slice(policyIndex + 1).some((item: Record<string, any>) => item.type === 'message' && item.role === 'developer'
          && item.content.some((part: Record<string, any>) => part.text?.startsWith('<rh_current_runtime_policy>'))), false)
        const retainedSeed = threadId === rootId ? rootContext : childAssignment
        assert.equal(JSON.stringify(body).split(retainedSeed).length - 1, 1, 'original scientific context was lost or replayed')
        firstUpdated.add(threadId as string)
        if (installed) {
          const usageId = threadId === rootId ? 'root-calculation-usage' : 'helper-calculation-usage'
          if (sequence === first) {
            const offered = body.input.filter((item: Record<string, any>) => item.type === 'additional_tools')
              .flatMap((item: Record<string, any>) => item.tools ?? [])
            const functions = offered.find((tool: Record<string, any>) => tool.type === 'namespace' && tool.name === 'functions')
            assert.equal(functions?.tools?.find((tool: Record<string, any>) => tool.name === 'exec')?.type, 'custom')
            answerFamily(call, { type: 'custom_tool_call', call_id: usageId, namespace: 'functions', name: 'exec',
              input: 'text(await tools.rh_mission_calculation({action:"usage"}))' })
            return
          }
          if (sequence === first + 1) {
            const returned = body.input.filter((item: Record<string, any>) =>
              item.type === 'custom_tool_call_output' && item.call_id === usageId)
            assert.equal(returned.length, 1)
            assert.ok(usageDispatched.has(call.threadId))
            const result = JSON.stringify(returned[0].output)
            for (const value of [expectedPin!, 'rh-calculations', 'assess', 'eight', 'level90', ...Object.values(engineering)]) {
              if (typeof value === 'string') assert.ok(result.includes(value), 'native usage omitted an installed calculation identity or guide')
            }
            usageObserved.add(call.threadId)
          }
        }
        if (threadId === rootId && sequence === 3 + Number(installed)) answerFamily(call, familyTool(call, 'followup_task', {
          target: 'instruction_child', message: 'Continue the same fixture assignment once using the current instructions.',
        }))
      })().catch(error => {
        failure ??= error
        if (!response.headersSent) response.writeHead(503, { 'Content-Length': 0 })
        response.end()
      })
    })
    server.on('upgrade', (request, socket) => {
      if (request.url !== '/v1/responses' || request.headers.authorization !== undefined) failure ??= new Error('Unexpected fixture WebSocket setup')
      sockets.add(socket)
      socket.once('close', () => sockets.delete(socket))
      socket.once('error', () => socket.destroy())
      socket.end('HTTP/1.1 426 Upgrade Required\r\nContent-Length: 0\r\nConnection: close\r\n\r\n', () => socket.destroy())
    })
    await new Promise<void>((resolve, reject) => { server!.once('error', reject); server!.listen(0, '127.0.0.1', resolve) })
    const address = server.address()
    assert.ok(address && typeof address !== 'string')
    fs.writeFileSync(path.join(codexHome, 'config.toml'), [`model = "${seedRuntime.model}"`, 'model_provider = "openai"',
      'cli_auth_credentials_store = "file"', 'project_root_markers = []',
      `openai_base_url = "http://127.0.0.1:${address.port}/v1"`, ''].join('\n'), { flag: 'wx', mode: 0o600 })
    assert.equal(fs.existsSync(path.join(codexHome, 'auth.json')), false)
    priorHome = process.env.CODEX_HOME
    process.env.CODEX_HOME = codexHome
    homeChanged = true
    const make = (release: string, runtime: typeof selectedRuntime) => new InstructionFamilyBoundary(runtime.native, workspace, {
      restartOnUnexpectedExit: false,
      goalPolicy: { permissionProfileId: 'managed-native-instruction-family', expectedCliVersion: runtime.version,
        expectedModelProvider: 'openai', expectedModel: runtime.model, reasoningEffort: effort, organicHelperReasoningEffort: effort,
        ...(release === releaseB ? { publicReasoningSummary: 'auto' as const } : {}),
        modelCatalogPath: installed ? runtime.catalog : path.join(release, path.basename(runtime.catalog)),
        appServerCwd, protectedRoot: codexHome,
        readOnlyRoots: installed ? [release] : [release, path.dirname(runtime.native)], networkAccess: false },
      trustedMcpServerIds: [], trustedAppIds: [], onGoalTermination: async () => undefined, onMissionFence: async () => undefined,
      async dynamicToolHandler(call, context) {
        try {
          assert.ok(deployment && release === releaseB && phase === 'first_updated_requests')
          assert.equal(call.tool, 'rh_mission_calculation')
          assert.deepEqual(call.arguments, { action: 'usage' })
          assert.ok(call.threadId === rootId || call.threadId === childId)
          assert.equal(context.executionId, originalRequest.executionId)
          assert.equal(context.rootThreadId, rootId)
          assert.equal(context.callerThreadId, call.threadId)
          assert.equal(context.turnId, call.turnId)
          assert.equal(context.parentThreadId, call.threadId === rootId ? null : rootId)
          assert.equal(Boolean(context.internalHelper), call.threadId === childId)
          assert.ok(!usageDispatched.has(call.threadId))
          usageDispatched.add(call.threadId)
          const tools = await deployment.tools()
          assert.equal(tools.state, 'installed')
          assert.deepEqual(tools.calculationPackage, { packageId: 'rh-calculations', identity: expectedPin })
          assert.deepEqual(tools.engineering, engineering)
          assert.deepEqual(tools.operations.map(op => op.id).sort(), ['assess', 'eight', 'level90'])
          for (const op of tools.operations) {
            assert.equal(op.backend, 'cpu')
            assert.equal(op.version, path.basename(repo))
            assert.equal(op.entrypoint, path.join(repo, 'native/research-calculation/calculate.py'))
          }
          return { success: true, contentItems: [{ type: 'inputText', text: JSON.stringify({ calculationTools: tools }) }] }
        } catch (error) {
          failure ??= error
          throw error
        }
      },
      onManagedParticipantIdentityMaterialized: async value => {
        identity = value
        assert.equal(value.executionId, originalRequest.executionId)
        if (value.activation === 'initial') rootId = value.threadId
        else {
          assert.equal(value.threadId, rootId)
          if (value.activation === 'recover') {
            const state = await boundary!.readManagedParticipantState(rootId)
            assert.equal(state.control?.held, true)
            assert.deepEqual(state.internalHelpers?.map(member => member.threadId), [childId])
            for (const [threadId, proof] of closedProofs) boundary!.restoreClosedManagedCustody(threadId, [proof], proof.custodyId)
          }
        }
      },
      onManagedParticipantBeforeRelease: async ({ threadId }) => {
        if (phase === 'seed_original_family' && sameProfile) {
          await deliverParticipantRuntimePolicy({ boundary: boundary!, operations,
            binding: { participantId: 'fixture-role1', executionId: originalRequest.executionId, nativeThreadId: threadId },
            policy: originalPolicy })
        }
      },
      onExecutionObservation: event => { if (event.source_method === 'core/native_process/close') physicallyClosed++ },
    })
    phase = 'seed_original_family'
    boundary = make(releaseA, seedRuntime)
    await boundary.startManagedParticipant(originalRequest, t.signal)
    await until(() => calls.some(call => call.threadId === rootId && call.sequence === 2)
      && calls.some(call => call.threadId === childId && call.sequence === 1))
    await boundary.parkManagedParticipant(rootId, 'operator_stop')
    for (const call of calls.filter(call => !call.answered)) answerFamily(call, 'Original fixture turn finished; retain this history.')
    await until(settled)
    assert.equal((await boundary.parkManagedParticipant(rootId, 'operator_stop')).state, 'parked')
    const originalState = await boundary.readManagedParticipantState(rootId)
    const originalGoal = structuredClone(originalState.goal)
    assert.equal(originalGoal?.status, 'paused')
    for (const member of [originalState, ...originalState.internalHelpers!]) {
      assert.ok(member.control)
      assert.deepEqual(member.commands, [])
      const rollout = await boundary.originalRollout(member.threadId, codexHome, seedRuntime.model, originalModelBase)
      originalRollouts.set(rollout, fs.readFileSync(rollout))
      histories.set(member.threadId, await history(boundary, member.threadId, t.signal))
    }
    phase = 'closed_instruction_update'
    await boundary.stop()
    await until(() => physicallyClosed === 1)
    assert.equal(boundary.isReady(), false)
    // Closure receipts derive from actual physical closure and its final held
    // member cuts, never merely from an intention to replace a Session.
    for (const member of [originalState, ...originalState.internalHelpers!]) {
      closedProofs.set(member.threadId, { custodyId: member.control!.custodyId, nativeThreadId: member.threadId,
        executionId: originalRequest.executionId, closedAt: new Date().toISOString(),
        finalCommandSequence: member.control!.commandSequence, commands: member.commands })
    }
    // Only the synthetic case needs artificial changes to its temporary carriers.
    if (!installed) for (const [relative, addition] of [
      ['AGENTS.md', 'Current common fixture instruction: preserve joint mathematical compatibility.'],
      [path.join('executive', 'role1', 'AGENTS.md'), 'Current Role1 fixture instruction: recognize combined complete RH reach.'],
    ]) {
      const source = path.join(releaseB, INSTRUCTIONS, relative!)
      fs.chmodSync(source, 0o600)
      fs.appendFileSync(source, `\n${addition}\n`)
      fs.chmodSync(source, 0o400)
    }
    const effective = effectiveParticipantModelRequest(effectiveParticipantInstructions(originalRequest, 'role1', releaseB, runtimeSelection.projectId),
      runtimeSelection, revisedAssignment)
    const rendered = resolveGoalEpochInstructions(effective, [releaseB])
    assert.equal(rendered.instructionSources.length, 3)
    for (const source of rendered.instructionSources) assert.ok(rendered.developerInstructions.includes(source.content))
    const policy = { ...runtimeSelection, assignmentInstructions: revisedAssignment,
      policyRevision: sameProfile ? 'fixture-mission@1:unchanged-mission-selection' : 'fixture-mission@2:updated-mission-selection', allowInternalHelpers: true,
      developerInstructions: rendered.developerInstructions } as const
    currentDeveloperInstructions = rendered.developerInstructions
    currentPolicyText = participantRuntimePolicyText(policy)
    assert.ok(currentPolicyText.includes(rendered.developerInstructions))
    assert.equal(currentPolicyText.split(participantRuntimeHelperAuthorityText(true, runtimeSelection.projectId)).length - 1, 1)
    assert.equal(currentPolicyText.split('<rh_current_assignment>').length - 1, 1)
    assert.ok(currentPolicyText.includes(JSON.stringify({ instructions: revisedAssignment })))
    assert.ok(!currentPolicyText.includes(originalAssignment))
    const requestsBeforeRecovery = calls.length
    boundary = make(releaseB, selectedRuntime)
    const recovered = await boundary.recoverManagedParticipant(rootId, effective, t.signal)
    assert.equal(recovered.threadId, rootId)
    assert.deepEqual(recovered.goal, originalGoal)
    assert.equal(calls.length, requestsBeforeRecovery)
    assert.equal(await settled(), true)
    for (const [threadId, originalHistory] of histories) assertOriginalNativeItems(await history(boundary, threadId, t.signal), originalHistory)
    assert.equal(boundary.methods.filter(method => method === 'thread/resume').length, 1)
    assert.equal(boundary.methods.some(method => ['thread/start', 'thread/inject_items', 'turn/start', 'thread/goal/set',
      'thread/goal/clear', 'thread/archive', 'turn/interrupt'].includes(method)), false)
    for (let attempt = 0; attempt < 2; attempt++) {
      await deliverCurrentMissionPurpose({ boundary, operations,
        binding: { participantId: 'fixture-role1', executionId: originalRequest.executionId, nativeThreadId: rootId } }, revisedMission)
      for (const threadId of [rootId, childId]) await deliverParticipantRuntimePolicy({ boundary, operations,
        binding: { participantId: 'fixture-role1', executionId: originalRequest.executionId, nativeThreadId: threadId }, policy })
    }
    assert.equal(calls.length, requestsBeforeRecovery, 'policy application must not admit cognition')
    for (const [threadId, originalHistory] of histories) {
      const updated = await history(boundary, threadId, t.signal)
      assertOriginalNativeItems(updated.slice(0, originalHistory.length), originalHistory)
    }
    phase = 'first_updated_requests'
    await boundary.resumeManagedParticipant(rootId, effective, t.signal)
    await until(() => calls.some(call => call.threadId === rootId && call.sequence === 4 + Number(installed))
      && calls.some(call => call.threadId === childId && call.sequence === 2 + Number(installed)))
    if (failure) throw failure
    if (installed) assert.deepEqual([...usageObserved].sort(), [rootId, childId].sort())
    await boundary.parkManagedParticipant(rootId, 'operator_stop')
    for (const call of calls.filter(call => !call.answered)) answerFamily(call, 'Updated fixture turn finished; preserve the original research history.')
    await until(settled)
    assert.deepEqual([...firstUpdated].sort(), [rootId, childId].sort())
    assert.equal(JSON.stringify(originalRequest), originalRequestBytes)
    for (const [threadId, originalHistory] of histories) {
      assertOriginalNativeItems((await history(boundary, threadId, t.signal)).slice(0, originalHistory.length), originalHistory)
    }
    for (const [rollout, prefix] of originalRollouts) assert.ok(fs.readFileSync(rollout).subarray(0, prefix.length).equals(prefix),
      'retained native rollout bytes changed during recovery')
    assert.equal(boundary.methods.some(method => ['thread/start', 'thread/inject_items', 'turn/start', 'thread/archive', 'turn/interrupt'].includes(method)), false)
    assert.equal((await boundary.parkManagedParticipant(rootId, 'operator_stop')).state, 'parked')
    await boundary.stop()
    await until(() => physicallyClosed === 2)
    passed = true
    t.diagnostic(JSON.stringify({ scope: 'Credentialless scripted native first-request instruction delivery; no model understanding or production claim.',
      original_model: seedRuntime.model, original_native: seedRuntime.version,
      recovered_model: selectedRuntime.model, recovered_native: selectedRuntime.version,
      retained_root_and_organic_helper: true, current_instructions_once_per_request: true, fresh_held_root_checked: sameProfile,
      ...(installed ? { original_release: path.basename(releaseA), selected_release: path.basename(releaseB),
        calculation_usage_members: usageObserved.size, installed_cpu_package: expectedPin,
        calculation_scope: 'Retained usage-only native tool and installed deployment; no launch or scientific effects.' } : {}),
      original_history_preserved: true,
      public_reasoning_summary_on_both_recovered_requests: 'auto',
      changed_purpose_once_at_owner_data_authority_on_executive: true,
      original_model_base_sha256: createHash('sha256').update(originalModelBase).digest('hex'),
      current_model_base_sha256: createHash('sha256').update(currentModelBase).digest('hex'),
      duplicate_delivery_count_per_request: 1, provider_requests: calls.length, requested_effort: effort, wire_effort: wireEffort,
      full_instructions_sha256: createHash('sha256').update(rendered.developerInstructions).digest('hex'),
      policy_sha256: createHash('sha256').update(currentPolicyText).digest('hex') }))
  } catch (error) {
    failure ??= error
    if (root) fs.writeFileSync(path.join(root, 'failure.json'), JSON.stringify({ phase, causes: failureCauses(failure) }), { mode: 0o600 })
  } finally {
    const cleanup: unknown[] = []
    if (boundary?.isReady()) {
      try {
        if (rootId) await boundary.retireManagedParticipant(rootId, { interrupt: true })
        await boundary.stop()
      } catch (error) { cleanup.push(failureCauses(error)) }
    }
    if (homeChanged) { if (priorHome === undefined) delete process.env.CODEX_HOME; else process.env.CODEX_HOME = priorHome }
    if (server) {
      for (const socket of sockets) socket.destroy()
      server.closeAllConnections()
      await new Promise<void>(resolve => server!.close(() => resolve()))
    }
    if (passed && cleanup.length === 0 && root) fs.rmSync(root, { recursive: true })
    if (failure || cleanup.length) throw new Error('Retained instruction family fixture failed: ' + JSON.stringify({ phase,
      causes: failure ? failureCauses(failure) : [], cleanup, requests: calls.map(call => ({ sequence: call.sequence,
        actor: call.threadId === rootId ? 'root' : 'helper', answered: call.answered })) }))
  }
})

test('retained BSD Role1 thread delivers updated Role1 and BSD project guides once per request with purpose and assignment unchanged', {
  skip: process.env.RH_MANAGED_NATIVE_CODEX ? false : 'requires the closed staging managed-native runtime selector',
  timeout: 90_000,
}, async t => {
  let phase = 'setup'
  let root: string | null = null
  let server: http.Server | null = null
  let boundary: InstructionFamilyBoundary | null = null
  let identity: ManagedParticipantMaterializedIdentity | null = null
  let priorHome: string | undefined
  let homeChanged = false
  let failure: unknown = null
  let passed = false
  let physicallyClosed = 0
  let rootId = ''
  let currentPolicyText = ''
  let currentDeveloperInstructions = ''
  const calls: FamilyProviderCall[] = []
  const counts = new Map<string, number>()
  const originalPolicyIds = new Set<string>()
  const sockets = new Set<Duplex>()
  let originalHistory: ManagedParticipantItemPage['data'] = []
  let originalRollout: { file: string; bytes: Buffer } | null = null
  let closedProof: ManagedParticipantClosedCustody | null = null
  const rootContext = 'RETAINED_BSD_DUAL_GUIDE_ROLE1_CONTEXT'
  const until = async (predicate: () => boolean | Promise<boolean>): Promise<void> => {
    const deadline = Date.now() + 10_000
    while (!await predicate()) {
      if (failure) throw failure
      t.signal.throwIfAborted()
      assert.ok(Date.now() < deadline, 'bounded BSD dual-guide fixture did not settle')
      await new Promise(resolve => setTimeout(resolve, 10))
    }
  }
  const settled = async (): Promise<boolean> => {
    const state = await boundary!.readManagedParticipantState(rootId)
    return state.freshness === 'fresh' && state.activeTurnId === null && state.control?.held === true
      && state.control.activeInference === 0 && state.control.admittedTools === 0
      && state.control.waitingInference === 0 && state.control.activeOwnerOperations === 0
      && state.pendingOwnerOperations === 0
  }
  try {
    assert.equal(process.platform, 'linux')
    for (const key of ['OPENAI_API_KEY', 'CODEX_API_KEY', 'OPENAI_ACCESS_TOKEN']) assert.equal(Boolean(process.env[key]), false)
    const native = requiredPath('RH_MANAGED_NATIVE_CODEX')
    const catalog = requiredPath('RH_MANAGED_NATIVE_MODEL_CATALOG')
    const parent = requiredPath('RH_MANAGED_NATIVE_FIXTURE_ROOT')
    assert.deepEqual(fs.readdirSync(parent), [])
    const repo = fs.realpathSync(path.resolve(path.dirname(catalog), '../../../../..'))
    const installed = process.env.VM_RH_TEST_INSTALLED_CALCULATION === '1'
    const prior = installed ? requiredPath('RH_MANAGED_NATIVE_PREDECESSOR_RELEASE') : null
    const effort = installed ? 'persistent' as const : 'ultra' as const
    assert.equal(catalog, path.join(repo, installed ? PINNED_MODEL_CATALOG_RELATIVE_PATH : CATALOG))
    const selectedRuntime = { native, catalog, model: installed ? PINNED_MODEL : MODEL,
      version: installed ? PINNED_CODEX_CLI_VERSION : CLI_VERSION }
    if (prior) {
      for (const release of [prior, repo]) {
        const { profile } = readReleaseModelRuntimeProfile(release)
        assert.equal(profile.provider, 'openai')
        assert.equal(profile.model, selectedRuntime.model)
        assert.equal(profile.native_cli_version, release === prior
          ? process.env.RH_MANAGED_NATIVE_PREDECESSOR_VERSION ?? selectedRuntime.version : selectedRuntime.version)
        assert.equal(profile.reasoning_effort, effort)
        assert.equal(profile.helper_reasoning_effort ?? profile.reasoning_effort, effort)
      }
    }
    const modelBase = (() => {
      const models = object(JSON.parse(fs.readFileSync(selectedRuntime.catalog, 'utf8'))).models
      const entries = models.filter((model: Record<string, any>) => model.slug === selectedRuntime.model)
      assert.equal(entries.length, 1)
      return String(entries[0].model_messages.instructions_template)
    })()
    root = fs.mkdtempSync(path.join(parent, 'bsd-dual-guide-'))
    const codexHome = path.join(root, 'codex-home')
    const workspace = path.join(root, 'participant-workspace')
    const appServerCwd = path.join(root, 'app-server')
    const releaseA = path.join(root, 'release-a')
    const releaseB = path.join(root, 'release-b')
    const commonSource = path.join(INSTRUCTIONS, 'AGENTS.md')
    const execSource = path.join(INSTRUCTIONS, 'executive', 'AGENTS.md')
    const role1Source = path.join(INSTRUCTIONS, 'executive', 'role1', 'AGENTS.md')
    const bsdGuideSource = projectGuidePath(BSD_PROJECT_ID)
    assert.ok(bsdGuideSource, 'BSD project guide path must be configured')
    // Check the entire delivered texts. A change of wording should never
    // require restoring a retired scientific instruction in a fixture.
    const role1Update = fs.readFileSync(path.join(repo, role1Source), 'utf8').trim()
    const bsdUpdate = fs.readFileSync(path.join(repo, bsdGuideSource), 'utf8').trim()
    assert.ok(role1Update && bsdUpdate)
    for (const directory of [codexHome, workspace, appServerCwd]) fs.mkdirSync(directory, { mode: 0o700 })
    for (const relative of [commonSource, execSource, role1Source, bsdGuideSource]) {
      const original = path.join(repo, relative)
      assert.ok(fs.lstatSync(original).isFile() && !fs.lstatSync(original).isSymbolicLink())
      for (const release of [releaseA, releaseB]) {
        const destination = path.join(release, relative)
        fs.mkdirSync(path.dirname(destination), { recursive: true, mode: 0o700 })
        let content: Buffer | string = fs.readFileSync(original)
        if (release === releaseA) {
          if (prior) content = fs.readFileSync(path.join(prior, relative))
          if ((relative === role1Source || relative === bsdGuideSource) && content.equals(fs.readFileSync(original))) {
            content = '# Prior fixture guide for ' + relative + '\n'
          }
        }
        fs.writeFileSync(destination, content, { flag: 'wx', mode: 0o400 })
      }
    }
    for (const release of [releaseA, releaseB]) {
      const destination = path.join(release, path.basename(selectedRuntime.catalog))
      fs.copyFileSync(selectedRuntime.catalog, destination, fs.constants.COPYFILE_EXCL)
      fs.chmodSync(destination, 0o400)
    }
    const originalAssignment = 'Credentialless BSD dual-guide fixture; keep Mission purpose and assignment unchanged.'
    const runtimeSelection = {
      projectId: BSD_PROJECT_ID,
      expectedModelProvider: 'openai',
      expectedModel: selectedRuntime.model,
      reasoningEffort: effort,
      helperReasoningEffort: effort,
    } as const
    const openingA = resolveParticipantInstructions(releaseA, 'role1', BSD_PROJECT_ID)
    assert.equal(openingA.roleInstructions.length, 1)
    const originalRequest = effectiveParticipantModelRequest({
      executionId: 'retained-bsd-dual-guide',
      mode: 'goal',
      objective: originalAssignment,
      developerInstructions: [...openingA.roleInstructions, 'Isolated scripted BSD engineering fixture.'].join('\n'),
      instructionHierarchy: openingA.instructionHierarchy,
      initialContextText: rootContext,
      allowInternalHelpers: true,
      dynamicTools: [],
      environments: [{ environmentId: 'local', cwd: workspace }],
      selectedCapabilities: { localRoots: [], mcpServers: [], apps: [], browser: null },
    }, runtimeSelection, originalAssignment)
    const originalRequestBytes = JSON.stringify(originalRequest)
    const originalDeveloperInstructions = resolveGoalEpochInstructions(originalRequest, [releaseA]).developerInstructions
    assert.equal(originalDeveloperInstructions.includes(role1Update), false)
    assert.equal(originalDeveloperInstructions.includes(bsdUpdate), false)
    const operations = new ParticipantOperationCustody(path.join(root, 'policy-operations'))
    const originalPolicy = {
      ...runtimeSelection,
      assignmentInstructions: originalAssignment,
      policyRevision: 'bsd-mission@2:unchanged-mission-selection',
      allowInternalHelpers: true,
      developerInstructions: originalDeveloperInstructions,
    } as const
    server = http.createServer((request, response) => {
      void (async () => {
        assert.equal(request.method, 'POST')
        assert.equal(request.url, '/v1/responses')
        assert.equal(request.headers.authorization, undefined)
        const chunks: Buffer[] = []
        let size = 0
        for await (const chunk of request) {
          size += chunk.length
          assert.ok(size < 8 * 1024 * 1024)
          chunks.push(Buffer.from(chunk))
        }
        const body = object(JSON.parse(Buffer.concat(chunks).toString('utf8')))
        const threadId = request.headers['thread-id']
        assert.equal(typeof threadId, 'string')
        assert.ok(identity && threadId === rootId)
        const sequence = (counts.get(threadId as string) ?? 0) + 1
        counts.set(threadId as string, sequence)
        const call: FamilyProviderCall = { threadId: threadId as string, sequence, body, response, answered: false }
        calls.push(call)
        const developerMessages = body.input.filter((item: Record<string, any>) => item.type === 'message' && item.role === 'developer')
          .map((item: Record<string, any>) => item.content.map((part: Record<string, any>) => part.text ?? '').join('\n'))
        const developerText = developerMessages.join('\n')
        if (phase === 'seed_original_family') {
          assert.equal(sequence, 1)
          assert.equal(developerText.split(originalDeveloperInstructions).length - 1, 1)
          assert.equal(developerText.includes(role1Update), false)
          assert.equal(developerText.includes(bsdUpdate), false)
          const seedPolicy = body.input.filter((item: Record<string, any>) => item.type === 'message' && item.role === 'developer'
            && item.content.some((part: Record<string, any>) => part.text?.startsWith('<rh_current_runtime_policy>')))
          assert.equal(seedPolicy.length, 1)
          originalPolicyIds.add(seedPolicy[0].id)
          return
        }
        assert.equal(phase, 'first_updated_requests', 'inference escaped held recovery boundary')
        assert.equal(sequence, 2)
        assert.equal(developerText.split(currentDeveloperInstructions).length - 1, 1,
          'first resumed BSD Role1 request must contain one complete copy of the updated developer instructions')
        assert.equal(developerText.split(role1Update).length - 1, 1,
          'updated Role1 guide must be delivered exactly once per request')
        assert.equal(developerText.split(bsdUpdate).length - 1, 1,
          'updated BSD project guide must be delivered exactly once per request')
        const equivalentPolicy = currentPolicyText.replace(currentDeveloperInstructions,
          'Use the identical developer instructions already supplied above.')
        const newPolicyMessages = body.input.filter((item: Record<string, any>) => item.type === 'message' && item.role === 'developer'
          && !originalPolicyIds.has(item.id) && item.content.some((part: Record<string, any>) =>
            part.text === currentPolicyText || part.text === equivalentPolicy))
        assert.equal(newPolicyMessages.length, 1, 'updated dual-guide policy must appear once')
        assert.equal(body.input.some((item: Record<string, any>) => item.type === 'message' && item.role === 'user'
          && item.content.some((part: Record<string, any>) => part.text?.includes('Current Mission purpose from the Mission Store'))), false,
          'unchanged Mission purpose must not inject a purpose update')
        assert.equal(JSON.stringify(body).split(rootContext).length - 1, 1,
          'original scientific context must be preserved once without replay')
      })().catch(error => {
        failure ??= error
        if (!response.headersSent) response.writeHead(503, { 'Content-Length': 0 })
        response.end()
      })
    })
    server.on('upgrade', (_request, socket) => {
      sockets.add(socket)
      socket.once('close', () => sockets.delete(socket))
      socket.once('error', () => socket.destroy())
      socket.end('HTTP/1.1 426 Upgrade Required\r\nContent-Length: 0\r\nConnection: close\r\n\r\n', () => socket.destroy())
    })
    await new Promise<void>((resolve, reject) => { server!.once('error', reject); server!.listen(0, '127.0.0.1', resolve) })
    const address = server.address()
    assert.ok(address && typeof address !== 'string')
    fs.writeFileSync(path.join(codexHome, 'config.toml'), [`model = "${selectedRuntime.model}"`, 'model_provider = "openai"',
      'cli_auth_credentials_store = "file"', 'project_root_markers = []',
      `openai_base_url = "http://127.0.0.1:${address.port}/v1"`, ''].join('\n'), { flag: 'wx', mode: 0o600 })
    priorHome = process.env.CODEX_HOME
    process.env.CODEX_HOME = codexHome
    homeChanged = true
    const make = (release: string) => new InstructionFamilyBoundary(selectedRuntime.native, workspace, {
      restartOnUnexpectedExit: false,
      goalPolicy: {
        permissionProfileId: 'managed-native-bsd-dual-guide',
        expectedCliVersion: selectedRuntime.version,
        expectedModelProvider: 'openai',
        expectedModel: selectedRuntime.model,
        reasoningEffort: effort,
        organicHelperReasoningEffort: effort,
        modelCatalogPath: path.join(release, path.basename(selectedRuntime.catalog)),
        appServerCwd,
        protectedRoot: codexHome,
        readOnlyRoots: [release, path.dirname(selectedRuntime.native)],
        networkAccess: false,
      },
      trustedMcpServerIds: [],
      trustedAppIds: [],
      onGoalTermination: async () => undefined,
      onMissionFence: async () => undefined,
      onManagedParticipantIdentityMaterialized: async value => {
        identity = value
        assert.equal(value.executionId, originalRequest.executionId)
        if (value.activation === 'initial') rootId = value.threadId
        else {
          assert.equal(value.threadId, rootId)
          if (value.activation === 'recover') {
            assert.ok(closedProof)
            boundary!.restoreClosedManagedCustody(rootId, [closedProof], closedProof.custodyId)
          }
        }
      },
      onManagedParticipantBeforeRelease: async ({ threadId }) => {
        if (phase === 'seed_original_family') {
          await deliverParticipantRuntimePolicy({
            boundary: boundary!,
            operations,
            binding: { participantId: 'fixture-bsd-role1', executionId: originalRequest.executionId, nativeThreadId: threadId },
            policy: originalPolicy,
          })
        }
      },
      onExecutionObservation: event => { if (event.source_method === 'core/native_process/close') physicallyClosed++ },
    })
    phase = 'seed_original_family'
    boundary = make(releaseA)
    await boundary.startManagedParticipant(originalRequest, t.signal)
    await until(() => calls.some(call => call.threadId === rootId && call.sequence === 1))
    await boundary.parkManagedParticipant(rootId, 'operator_stop')
    for (const call of calls.filter(call => !call.answered)) answerFamily(call, 'Original BSD fixture turn finished; retain history.')
    await until(settled)
    assert.equal((await boundary.parkManagedParticipant(rootId, 'operator_stop')).state, 'parked')
    const originalState = await boundary.readManagedParticipantState(rootId)
    assert.ok(originalState.control)
    const rolloutFile = await boundary.originalRollout(rootId, codexHome, selectedRuntime.model, modelBase)
    originalRollout = { file: rolloutFile, bytes: fs.readFileSync(rolloutFile) }
    originalHistory = await history(boundary, rootId, t.signal)
    phase = 'closed_instruction_update'
    await boundary.stop()
    await until(() => physicallyClosed === 1)
    closedProof = {
      custodyId: originalState.control.custodyId,
      nativeThreadId: rootId,
      executionId: originalRequest.executionId,
      closedAt: new Date().toISOString(),
      finalCommandSequence: originalState.control.commandSequence,
      commands: originalState.commands,
    }
    // Rebind both Role1 and BSD project guides to releaseB while keeping Mission purpose and assignment unchanged.
    const effective = effectiveParticipantModelRequest(
      effectiveParticipantInstructions(originalRequest, 'role1', releaseB, BSD_PROJECT_ID),
      runtimeSelection,
      originalAssignment,
    )
    const rendered = resolveGoalEpochInstructions(effective, [releaseB])
    assert.equal(rendered.instructionSources.length, 3)
    assert.equal(rendered.developerInstructions.split(role1Update).length - 1, 1)
    assert.equal(rendered.developerInstructions.split(bsdUpdate).length - 1, 1)
    const updatedPolicy = {
      ...runtimeSelection,
      assignmentInstructions: originalAssignment,
      policyRevision: originalPolicy.policyRevision,
      allowInternalHelpers: true,
      developerInstructions: rendered.developerInstructions,
    } as const
    currentDeveloperInstructions = rendered.developerInstructions
    currentPolicyText = participantRuntimePolicyText(updatedPolicy)
    assert.ok(currentPolicyText.includes(JSON.stringify({ instructions: originalAssignment })))
    const requestsBeforeRecovery = calls.length
    boundary = make(releaseB)
    const recovered = await boundary.recoverManagedParticipant(rootId, effective, t.signal)
    assert.equal(recovered.threadId, rootId)
    assert.equal(calls.length, requestsBeforeRecovery)
    assert.equal(await settled(), true)
    assertOriginalNativeItems(await history(boundary, rootId, t.signal), originalHistory)
    // Deliver updated policy twice to confirm idempotency with unchanged Mission purpose and assignment.
    for (let attempt = 0; attempt < 2; attempt++) {
      await deliverParticipantRuntimePolicy({
        boundary,
        operations,
        binding: { participantId: 'fixture-bsd-role1', executionId: originalRequest.executionId, nativeThreadId: rootId },
        policy: updatedPolicy,
      })
    }
    assert.equal(calls.length, requestsBeforeRecovery, 'policy delivery must not admit inference')
    phase = 'first_updated_requests'
    await boundary.resumeManagedParticipant(rootId, effective, t.signal)
    await until(() => calls.some(call => call.threadId === rootId && call.sequence === 2))
    await boundary.parkManagedParticipant(rootId, 'operator_stop')
    for (const call of calls.filter(call => !call.answered)) answerFamily(call, 'Resumed BSD dual-guide turn finished.')
    await until(settled)
    assert.equal(JSON.stringify(originalRequest), originalRequestBytes)
    const finalHistory = await history(boundary, rootId, t.signal)
    assertOriginalNativeItems(finalHistory.slice(0, originalHistory.length), originalHistory)
    assert.ok(fs.readFileSync(originalRollout.file).subarray(0, originalRollout.bytes.length).equals(originalRollout.bytes),
      'retained native rollout prefix bytes changed during BSD dual-guide transition')
    await boundary.stop()
    await until(() => physicallyClosed === 2)
    passed = true
  } catch (error) {
    failure ??= error
    if (root) fs.writeFileSync(path.join(root, 'failure.json'), JSON.stringify({ phase, causes: failureCauses(failure) }), { mode: 0o600 })
  } finally {
    const cleanup: unknown[] = []
    if (boundary?.isReady()) {
      try {
        if (rootId) await boundary.retireManagedParticipant(rootId, { interrupt: true })
        await boundary.stop()
      } catch (error) { cleanup.push(failureCauses(error)) }
    }
    if (homeChanged) { if (priorHome === undefined) delete process.env.CODEX_HOME; else process.env.CODEX_HOME = priorHome }
    if (server) {
      for (const socket of sockets) socket.destroy()
      server.closeAllConnections()
      await new Promise<void>(resolve => server!.close(() => resolve()))
    }
    if (passed && cleanup.length === 0 && root) fs.rmSync(root, { recursive: true })
    if (failure || cleanup.length) throw new Error('BSD dual-guide transition fixture failed: ' + JSON.stringify({
      phase, causes: failure ? failureCauses(failure) : [], cleanup,
    }))
  }
})

/** The simulated provider only supplies an opaque V2 checkpoint and scripted turn endings.
 * Codex chooses the retained inputs, stores their metadata and builds every request itself. */
test('native assignment instruction projection retains exact communication reads across real compaction', {
  skip: process.env.RH_MANAGED_NATIVE_CODEX ? false : 'requires the closed staging managed-native runtime selector',
  timeout: 90_000,
}, async t => {
  const native = requiredPath('RH_MANAGED_NATIVE_CODEX')
  const catalog = requiredPath('RH_MANAGED_NATIVE_MODEL_CATALOG')
  const parent = requiredPath('RH_MANAGED_NATIVE_FIXTURE_ROOT')
  assert.deepEqual(fs.readdirSync(parent), [])
  for (const key of ['OPENAI_API_KEY', 'CODEX_API_KEY', 'OPENAI_ACCESS_TOKEN']) assert.equal(Boolean(process.env[key]), false)
  const root = fs.mkdtempSync(path.join(parent, 'assignment-projection-'))
  const codexHome = path.join(root, 'codex-home')
  const workspace = path.join(root, 'workspace')
  const cwd = path.join(root, 'app-server')
  for (const directory of [codexHome, workspace, cwd]) fs.mkdirSync(directory, { mode: 0o700 })
  const requests: Array<Record<string, any>> = []
  const checkpoint = 'STAGING_OPAQUE_ASSIGNMENT_CHECKPOINT'
  const deadline = Date.now() + 60_000
  let failure: unknown
  let completions = 0
  let phase = 'start'
  let boundary: InstructionFamilyBoundary | undefined
  let originalThread = ''
  let passed = false
  const priorHome = process.env.CODEX_HOME
  const until = async (test: () => boolean): Promise<void> => {
    while (!test()) {
      if (failure) throw failure
      t.signal.throwIfAborted()
      assert.ok(Date.now() < deadline, 'bounded native assignment fixture stalled during ' + phase)
      await new Promise(resolve => setTimeout(resolve, 10))
    }
  }
  const server = http.createServer((request, response) => {
    void (async () => {
      assert.equal(request.url, '/v1/responses')
      assert.equal(request.method, 'POST')
      assert.equal(request.headers.authorization, undefined)
      const chunks = []
      for await (const chunk of request) chunks.push(chunk)
      const body = object(JSON.parse(Buffer.concat(chunks).toString('utf8')))
      assert.equal(body.model, MODEL)
      assert.equal(body.reasoning?.effort, 'xhigh')
      assert.equal(request.headers['thread-id'], originalThread)
      const compact = body.input.some((item: Record<string, any>) => item.type === 'compaction_trigger')
      requests.push(body)
      answerFamily({ threadId: originalThread, sequence: requests.length, response, body, answered: false },
        compact ? { type: 'compaction', encrypted_content: checkpoint } : 'Staging turn ended.')
    })().catch(error => { failure = error; response.destroy() })
  })
  server.on('upgrade', (_request, socket) => {
    socket.on('error', () => socket.destroy())
    socket.end('HTTP/1.1 426 Upgrade Required\r\nContent-Length: 0\r\nConnection: close\r\n\r\n')
  })
  const target = { kind: 'participant', id: 'participant.assignment-fixture' } as const
  const recipient = () => ({ participantId: target.id, executionId: 'exact-assignment-fixture',
    nativeThreadId: originalThread || 'before-native-launch', acceptsInput: true })
  let delivery: 'template' | 'active' | 'held' = 'template'
  const communications = new ParticipantCommunications(path.join(root, 'communications'), {
    authorize: async () => undefined,
    resolve: async () => recipient(),
    present: async (worker, input, onPrepared) => {
      // Generate one exactly Host-shaped presentation for an ordinary untrusted user.
      // It is never sent through the corresponding managed delivery.
      if (delivery === 'template') return { state: 'accepted' }
      return boundary!.presentParticipantInput(worker.nativeThreadId, input,
        delivery === 'held' ? { requireHeld: true, onPrepared } : {})
    },
    reconcile: async () => { throw new Error('unexpected fixture delivery reconciliation') },
  })
  const notice = async (scope: string, revision: number, instructions: string, author: 'owner' | 'participant' = 'owner') => {
    const operation = 'assignment-fixture.' + scope + '.r' + revision
    const id = 'assignment.' + scope
    const document = { schema_version: 1, mission_id: 'mission.staging.assignment-projection', record_kind: 'assignment',
      record_id: id, responsibility_id: 'responsibility.fixture', parent_assignment_id: null, role: 'researcher',
      formal_scope: null, instructions, lifecycle: 'active', current_holder_participant_id: target.id,
      holder_generation: 1, routine_succession: true, created_by: 'participant.fixture-role1',
      last_direction_by: 'participant.fixture-role1', reason: 'Scoped fixture revision ' + revision }
    const body = JSON.stringify({ kind: 'organization_owner_change', original_operation_id: operation,
      operation: revision === 1 ? 'assign_work' : 'revise_assignment',
      changes: [{ record_kind: 'assignment', record_id: id, revision, payload_digest: participantDigest(document), document }],
      meaning: 'These are committed shared-owner changes. Reconcile the applicable current mandate, assignment and reliance before continuing affected work; a message is not a new scientific assertion or authority outside those records.' })
    const references = [{ owner: 'mission_organization', operation_id: operation }]
    const saved = author === 'owner' ? await communications.reportOwnerEvent({ owner: 'mission_organization',
      operation_id: operation + ':participant:' + target.id, target, body, references }) :
      (await communications.execute({ operation: 'send', operation_id: operation, target, body, references,
        attention: 'next_input' }, { participantId: 'participant.fixture-sender', executionId: 'execution.fixture-sender',
        nativeThreadId: 'thread.fixture-sender' })).communication as ParticipantCommunication
    const attempt = saved.deliveries.at(-1)
    assert.equal(attempt?.outcome.state, 'accepted', 'delivery admission ' + phase + ' / ' + scope)
    assert.ok(attempt?.presentation)
    if (author === 'owner') assert.match(attempt.delivery_id, /^org-notice:[a-f0-9]{64}:[a-f0-9]{40}$/)
    else assert.match(attempt.delivery_id, /^participant-mail:[a-f0-9]{64}:[a-f0-9]{64}$/)
    return { id: saved.message_id, text: attempt.presentation, body, instructions, revision }
  }
  type Notice = Awaited<ReturnType<typeof notice>>
  const findWireText = (input: Array<Record<string, any>>, message: Notice): string => {
    const found: string[] = []
    for (const item of input) if (item.type === 'message' && item.role === 'user') {
      for (const part of item.content) if (part.type === 'input_text' && typeof part.text === 'string') {
        try {
          if (JSON.parse(part.text)?.message_id === message.id) found.push(part.text)
        } catch { /* ordinary non-JSON user input */ }
      }
    }
    assert.equal(found.length, 1, 'one visible receipt for ' + message.id + ' during ' + phase)
    return found[0]!
  }
  const repeated = 'Check Γ over ℚ. Preserve the hypothesis “𝔽₇ is fixed”.\n'.repeat(11)
  const plain = repeated + 'Treat every rational point exactly.'
  const prefix = repeated + 'The endpoint is ½🧮'
  const append = prefix + '\nRetain the exceptional case at 𝔭. Test Γ and the 🧮 boundary accurately.'
  const changed = repeated.replace('Γ over ℚ', 'Γ over ℝ') + 'Treat every rational point exactly.'
  try {
    await new Promise<void>((resolve, reject) => { server.once('error', reject); server.listen(0, '127.0.0.1', resolve) })
    const address = server.address()
    assert.ok(address && typeof address !== 'string')
    fs.writeFileSync(path.join(codexHome, 'config.toml'), [`model = "${MODEL}"`, 'model_provider = "openai"',
      'cli_auth_credentials_store = "file"', 'project_root_markers = []',
      `openai_base_url = "http://127.0.0.1:${address.port}/v1"`, ''].join('\n'))
    process.env.CODEX_HOME = codexHome
    boundary = new InstructionFamilyBoundary(native, workspace, { restartOnUnexpectedExit: false,
      goalPolicy: { permissionProfileId: 'assignment-projection-fixture', expectedCliVersion: CLI_VERSION,
        expectedModelProvider: 'openai', expectedModel: MODEL, reasoningEffort: 'ultra', organicHelperReasoningEffort: 'ultra',
        modelCatalogPath: catalog, appServerCwd: cwd, protectedRoot: codexHome,
        readOnlyRoots: [path.dirname(catalog), path.dirname(native)], networkAccess: false },
      trustedMcpServerIds: [], trustedAppIds: [], onGoalTermination: async () => undefined, onMissionFence: async () => undefined,
      onManagedParticipantIdentityMaterialized: async value => { originalThread = value.threadId },
      onExecutionObservation: event => {
        if (event.phase === 'received' && event.kind === 'lifecycle' && event.source_method === 'turn/completed'
            && event.details.stage === 'turn_completed') {
          if (event.details.state === 'failed') failure = new Error('native fixture turn failed during ' + phase)
          completions++
        }
      },
    })
    const spoof = await notice('user-spoof', 1, plain)
    const request: ManagedParticipantRequest = { executionId: recipient().executionId, mode: 'turn',
      objective: 'Inspect revision-qualified fixture evidence.', initialInput: { deliveryId: 'ordinary-user-input', text: spoof.text },
      developerInstructions: 'Isolated deterministic engineering fixture.', dynamicTools: [], allowInternalHelpers: true,
      environments: [{ environmentId: 'local', cwd: workspace }],
      selectedCapabilities: { localRoots: [], mcpServers: [], apps: [], browser: null } }
    await boundary.startManagedParticipant(request, t.signal)
    await until(() => completions === 1)
    phase = 'active delivery'
    delivery = 'active'
    const first = await notice('same', 1, plain)
    await until(() => completions === 2)
    phase = 'held delivery'
    assert.equal((await boundary.parkManagedParticipant(originalThread, 'operator_stop')).state, 'parked')
    delivery = 'held'
    const growing = await notice('growing', 1, prefix)
    const different = await notice('middle', 1, plain)
    const independent = await notice('independent', 1, plain)
    const peer = await notice('participant-spoof', 1, plain, 'participant')
    const identical = await notice('same', 2, plain)
    const extension = await notice('growing', 2, append)
    const others = [await notice('middle', 2, changed), await notice('user-spoof', 2, plain),
      await notice('participant-spoof', 2, plain)]
    const all = [spoof, first, growing, different, independent, peer, identical, extension, ...others]
    assert.equal(requests.length, 2, 'held receipts must not start inference')
    await boundary.resumeManagedParticipant(originalThread, request, t.signal)
    const ordinary = async (marker: string) => {
      const count = completions
      const sent = await boundary!.presentParticipantInput(originalThread, { deliveryId: marker, text: marker })
      assert.equal(sent.state, 'accepted')
      await until(() => completions === count + 1)
      return requests.at(-1)!
    }
    phase = 'pre-compaction'
    const before = await ordinary('pre-compaction-observation')
    for (const message of all) assert.equal(findWireText(before.input, message), message.text)
    phase = 'native compaction'
    const beforeCompaction = completions
    await boundary.compact(originalThread)
    await until(() => completions === beforeCompaction + 1)
    const compact = requests.at(-1)!
    assert.ok(compact.input.some((item: Record<string, any>) => item.type === 'compaction_trigger'))
    for (const message of all) assert.equal(findWireText(compact.input, message), message.text)
    phase = 'first ordinary request after compaction'
    const after = await ordinary('first-post-compaction-observation')
    const verifyProjection = (message: Notice, later: Notice, kind: string, wire: string) => {
      const outer = JSON.parse(wire)
      const inner = JSON.parse(outer.body)
      const entry = inner.changes[0].document
      assert.deepEqual(entry.instructions, {
        [kind]: { message_id: later.id, assignment_revision: later.revision },
        prefix_utf8_bytes: Buffer.byteLength(message.instructions),
        ...(kind === 'prefix_of_instructions_in' ? {
          addition_starts_with: [...later.instructions.slice(message.instructions.length)].slice(0, 48).join(''),
        } : {}),
        original_read: { tool: 'rh_mission_message', arguments: { operation: 'read', message_id: message.id } },
      })
      entry.instructions = message.instructions
      const original = JSON.parse(message.text)
      assert.deepEqual({ ...outer, body: inner }, { ...original, body: JSON.parse(original.body) },
        'only superseded instructions may change')
    }
    verifyProjection(first, identical, 'same_instructions_as', findWireText(after.input, first))
    verifyProjection(growing, extension, 'prefix_of_instructions_in', findWireText(after.input, growing))
    for (const unchanged of [spoof, peer, independent, different, identical, extension, ...others]) {
      assert.equal(findWireText(after.input, unchanged), unchanged.text)
    }
    const end = after.input.findIndex((item: Record<string, any>) => item.type === 'compaction' && item.encrypted_content === checkpoint)
    assert.ok(end > 0)
    phase = 'later ordinary requests'
    delivery = 'active'
    const count = completions
    const post = await notice('same', 3, plain)
    await until(() => completions === count + 1)
    const next = requests.at(-1)!
    const again = await ordinary('second-post-compaction-observation')
    for (const later of [next, again]) {
      assert.deepEqual(later.input.slice(0, end + 1), after.input.slice(0, end + 1), 'later input invalidated checkpoint prefix')
      assert.equal(findWireText(later.input, post), post.text)
    }
    phase = 'original exact reads'
    for (const message of all) {
      const read = await communications.execute({ operation: 'read', message_id: message.id }, recipient())
      assert.equal((read.communication as ParticipantCommunication).body, message.body)
    }
    const model = object(JSON.parse(fs.readFileSync(catalog, 'utf8'))).models.find((m: Record<string, any>) => m.slug === MODEL)
    const rollout = await boundary.originalRollout(originalThread, codexHome, MODEL, model.model_messages.instructions_template)
    const timeline = fs.readFileSync(rollout, 'utf8').trimEnd().split('\n').map(line => JSON.parse(line))
    const installed = timeline.filter(line => line.type === 'compacted').at(-1)?.payload.replacement_history
    assert.ok(Array.isArray(installed))
    const original = timeline.filter(line => line.type === 'response_item').map(line => line.payload)
    for (const message of all) {
      assert.equal(findWireText(original, message), message.text)
      assert.equal(findWireText(installed, message), message.text)
    }
    const replacements = new Map([first, growing].map(message => [findWireText(after.input, message), message.text]))
    const preceding = structuredClone(after.input)
    for (const item of preceding) if (item.type === 'message' && item.role === 'user') {
      for (const part of item.content) if (replacements.has(part.text)) part.text = replacements.get(part.text)
    }
    const actualBytes = Buffer.byteLength(JSON.stringify(after.input))
    const originalBytes = Buffer.byteLength(JSON.stringify(preceding))
    assert.ok(actualBytes < originalBytes, 'projection must shorten this actual serialized request')
    t.diagnostic(JSON.stringify({ real_compaction: true, authenticated_active_and_held: true, consecutive_prefix_stable: true,
      requests: requests.length, exact_message_reads: all.length, unchanged_rollout_and_checkpoint: true,
      projected: 2, control_messages_unchanged: all.length - 2, ordinary_input_bytes: actualBytes,
      same_ordinary_input_with_original_text_bytes: originalBytes, saved_serialized_bytes: originalBytes - actualBytes,
      consecutive_unchanged_checkpoint_prefix_bytes: Buffer.byteLength(JSON.stringify(after.input.slice(0, end + 1))),
      scoped_to_loopback_provider: true }))
    passed = true
  } catch (error) {
    fs.writeFileSync(path.join(root, 'failure.json'), JSON.stringify({ phase, causes: failureCauses(failure || error) }), { mode: 0o600 })
    throw error
  } finally {
    try {
      if (boundary?.isReady()) {
        if (originalThread) await boundary.retireManagedParticipant(originalThread, { interrupt: true })
        await boundary.stop()
      }
    } finally {
      if (priorHome === undefined) delete process.env.CODEX_HOME
      else process.env.CODEX_HOME = priorHome
      server.closeAllConnections()
      if (server.listening) await new Promise<void>(resolve => server.close(() => resolve()))
      if (passed) fs.rmSync(root, { recursive: true })
    }
  }
})

test('retained native worker selects discovery fields across private transport pages in one Code Mode call', {
  skip: process.env.RH_MANAGED_NATIVE_CODEX ? false : 'requires the closed staging managed-native runtime selector',
  timeout: 90_000,
}, async t => {
  const binary = requiredPath('RH_MANAGED_NATIVE_CODEX')
  const catalog = requiredPath('RH_MANAGED_NATIVE_MODEL_CATALOG')
  const parent = requiredPath('RH_MANAGED_NATIVE_FIXTURE_ROOT')
  for (const key of ['OPENAI_API_KEY', 'CODEX_API_KEY', 'OPENAI_ACCESS_TOKEN']) assert.equal(Boolean(process.env[key]), false)
  const root = fs.mkdtempSync(path.join(parent, 'discovery-projection-'))
  const home = path.join(root, 'codex-home'), workspace = path.join(root, 'workspace'), cwd = path.join(root, 'app-server')
  for (const directory of [home, workspace, cwd]) fs.mkdirSync(directory, { mode: 0o700 })
  const priorHome = process.env.CODEX_HOME
  const pages = new ParticipantResultCustody(path.join(root, 'stored-results'))
  const read = 'rh_mission_research_read', page = 'rh_mission_research_read_page'
  const marker = 'NATIVE_FIXTURE_BODY_MUST_STAY_INSIDE_CODE_MODE'
  const bulky = marker + 'ℚ'.repeat(PARTICIPANT_RESULT_PAGE_BYTES)
  // The selected qualification sits past two entire physical pages. A preview of
  // the first page cannot satisfy the assertion. Only the source body is synthetic.
  const discovery = { result: { mode: 'discover', items: [
    { record_id: 'first-record', passage: { text: bulky } },
    { record_id: 'last-record', passage: { text: 'Only for the fixed twist.' } },
  ] } }
  const input = { mode: 'retrieve', selection: { mode: 'discover', purpose: 'Inspect a selected result.', query: 'twist' } }
  const family: string[] = []
  const fullOffsets: number[] = [], rawOffsets: number[] = [], refusedOffsets: number[] = []
  let retained = '', requests = 0, reads = 0, finished = 0
  let boundary: CodexAppServerBoundary | undefined
  let failure: unknown, passed = false
  const server = http.createServer((request, response) => {
    void (async () => {
      assert.equal(request.url, '/v1/responses')
      assert.equal(request.method, 'POST')
      assert.equal(request.headers.authorization, undefined)
      const chunks: Buffer[] = []
      for await (const chunk of request) chunks.push(Buffer.from(chunk))
      const wire = Buffer.concat(chunks).toString('utf8')
      assert.ok(!wire.includes(marker) && !wire.includes('ℚ'.repeat(1024)), 'raw source passage reached provider context')
      const body = object(JSON.parse(wire))
      assert.equal(body.model, MODEL)
      const thread = request.headers['thread-id']
      assert.equal(typeof thread, 'string')
      family.push(thread as string)
      requests++
      const call = { response, threadId: thread as string, sequence: requests, body, answered: false }
      if (requests === 1) {
        answerFamily(call, 'Retain this original worker and its tool roster for the next turn.')
      } else if (requests === 2) {
        assert.equal(thread, retained)
        // This reproduces the failed production idiom without any page-handling
        // code in the ordinary request. The second request explicitly selects raw transport.
        answerFamily(call, { type: 'custom_tool_call', name: 'exec', call_id: 'research-projection', input:
          'const request=' + JSON.stringify(input) + ';\n'
          + 'const answer=JSON.parse(await tools.rh_mission_research_read(request));\n'
          + 'const selected=answer.result.items.map(item=>item.record_id);\n'
          + 'const raw=JSON.parse(await tools.rh_mission_research_read.firstPage(request));\n'
          + 'const next=JSON.parse(await tools.rh_mission_research_read_page({handle:raw.handle,offset:raw.next_offset}));\n'
          + 'let failedAtOffset=false; try { await tools.rh_mission_research_read({...request,selection:{...request.selection,query:"refused continuation"}}); }'
          + ' catch (error) { failedAtOffset=/Research result incomplete at/.test(error.message) && error.message.includes(\'"offset":\'); }\n'
          + 'text(JSON.stringify({selected,last:answer.result.items.at(-1).passage.text,failedAtOffset,'
          + 'firstCharacters:answer.result.items[0].passage.text.length,rawTransport:raw.transport,'
          + 'rawPartial:!raw.complete,rawAdvanced:next.offset===raw.next_offset && next.handle===raw.handle}));' })
      } else {
        assert.equal(requests, 3, 'no intermediate model request is needed to fetch a transport page')
        const entry = body.input.find((item: Record<string, any>) => item.type === 'custom_tool_call_output'
          && item.call_id === 'research-projection')
        const output = typeof entry?.output === 'string' ? entry.output : entry?.output?.filter(
          (part: Record<string, any>) => part.type === 'input_text').map((part: Record<string, any>) => part.text).join('\n')
        assert.equal(typeof output, 'string')
        const receipt = output.split('\n').find((line: string) => line.startsWith('{"selected":'))
        assert.ok(receipt, 'worker failed to select fields from the logical research result')
        assert.deepEqual(JSON.parse(receipt), { selected: ['first-record', 'last-record'], last: 'Only for the fixed twist.',
          failedAtOffset: true, firstCharacters: bulky.length, rawTransport: 'host_private_json_pages', rawPartial: true, rawAdvanced: true })
        answerFamily(call, 'The selected original result is readable.')
      }
    })().catch(error => { failure = error; response.destroy() })
  })
  server.on('upgrade', (_request, socket) => {
    socket.on('error', () => socket.destroy())
    socket.end('HTTP/1.1 426 Upgrade Required\r\nContent-Length: 0\r\nConnection: close\r\n\r\n')
  })
  const deadline = Date.now() + 60_000
  const awaitCompletion = async (count: number) => {
    while (finished < count) {
      if (failure) throw failure
      t.signal.throwIfAborted()
      assert.ok(Date.now() < deadline, 'native research-read projection fixture exceeded its deadline')
      await new Promise(resolve => setTimeout(resolve, 10))
    }
    if (failure) throw failure
  }
  try {
    await new Promise<void>((resolve, reject) => { server.once('error', reject); server.listen(0, '127.0.0.1', resolve) })
    const address = server.address()
    assert.ok(address && typeof address !== 'string')
    fs.writeFileSync(path.join(home, 'config.toml'), ['model = "' + MODEL + '"', 'model_provider = "openai"',
      'cli_auth_credentials_store = "file"', 'project_root_markers = []',
      'openai_base_url = "http://127.0.0.1:' + address.port + '/v1"', ''].join('\n'))
    process.env.CODEX_HOME = home
    boundary = new CodexAppServerBoundary(binary, workspace, { restartOnUnexpectedExit: false,
      goalPolicy: { permissionProfileId: 'staging-discovery-projection', expectedCliVersion: CLI_VERSION,
        expectedModelProvider: 'openai', expectedModel: MODEL, reasoningEffort: 'ultra', organicHelperReasoningEffort: 'ultra',
        modelCatalogPath: catalog, appServerCwd: cwd, protectedRoot: home, readOnlyRoots: [path.dirname(binary), path.dirname(catalog)],
        networkAccess: false },
      trustedMcpServerIds: [], trustedAppIds: [], onGoalTermination: async () => undefined, onMissionFence: async () => undefined,
      onManagedParticipantIdentityMaterialized: async identity => { retained = identity.threadId },
      onExecutionObservation: event => {
        if (event.phase === 'received' && event.kind === 'lifecycle' && event.source_method === 'turn/completed'
            && event.details.stage === 'turn_completed') {
          finished++
          if (event.details.state === 'failed') failure ??= new Error('native recovery test turn failed')
        }
      },
      dynamicToolHandler: async call => {
        assert.equal(call.threadId, retained)
        const binding = { participantId: 'researcher.staging', executionId: 'staging-reader', nativeThreadId: call.threadId }
        if (call.tool === read) {
          reads++
          assert.deepEqual(call.arguments, reads === 3 ? { ...input, selection: { ...input.selection, query: 'refused continuation' } } : input)
          return pages.project(discovery, true, binding, call.callId)
        }
        assert.equal(call.tool, page)
        const physical = await pages.read(call.arguments, binding)
        if (reads === 3) {
          refusedOffsets.push(physical.offset as number)
          return { success: false, contentItems: [{ type: 'inputText', text: JSON.stringify({ error: { code: 'unavailable' } }) }] }
        }
        const collectedOffsets = reads === 1 ? fullOffsets : rawOffsets
        collectedOffsets.push(physical.offset as number)
        return { success: true, contentItems: [{ type: 'inputText', text: JSON.stringify(physical) }] }
      },
    })
    const original: ManagedParticipantRequest = { executionId: 'staging-reader', mode: 'turn',
      objective: 'Read selected research in an isolated staging fixture.',
      initialInput: { deliveryId: 'first-staging-turn', text: 'Preserve this worker for a later read.' },
      developerInstructions: 'Credentialless deterministic staging fixture.', allowInternalHelpers: true,
      dynamicTools: [{ type: 'function', name: read, description: 'Shared scientific research retrieval.',
        inputSchema: { type: 'object', properties: { mode: { type: 'string' }, selection: { type: 'object' } }, required: ['mode'] } },
      { type: 'function', name: page, description: 'Fetch one private physical page.',
        inputSchema: { type: 'object', properties: { handle: { type: 'string' }, offset: { type: 'integer' } }, required: ['handle', 'offset'] } }],
      environments: [{ environmentId: 'local', cwd: workspace }], selectedCapabilities: { localRoots: [], mcpServers: [], apps: [], browser: null } }
    const identity = await boundary.startManagedParticipant(original, t.signal)
    await awaitCompletion(1)
    assert.equal((await boundary.parkManagedParticipant(identity.threadId, 'operator_stop')).state, 'parked')
    const resumed = await boundary.resumeManagedParticipant(identity.threadId, original, t.signal)
    assert.equal(resumed.threadId, identity.threadId)
    const sent = await boundary.presentParticipantInput(identity.threadId, { deliveryId: 'resumed-staging-turn', text: 'Read the selected search now.' })
    assert.equal(sent.state, 'accepted')
    await awaitCompletion(2)
    assert.deepEqual(family, Array(3).fill(identity.threadId))
    assert.equal(reads, 3)
    assert.ok(fullOffsets.length >= 2)
    assert.deepEqual(rawOffsets, [fullOffsets[0]])
    assert.deepEqual(refusedOffsets, [fullOffsets[0]])
    t.diagnostic(JSON.stringify({ retained_thread: true, provider_requests: requests, selected_records: 2,
      full_result_page_continuations: fullOffsets.length, explicit_page_continuations: rawOffsets.length,
      incomplete_result_rejected: true, original_body_in_provider_context: false }))
    passed = true
  } finally {
    try {
      if (boundary?.isReady()) {
        if (retained) await boundary.retireManagedParticipant(retained, { interrupt: true })
        await boundary.stop()
      }
    } finally {
      if (priorHome === undefined) delete process.env.CODEX_HOME
      else process.env.CODEX_HOME = priorHome
      server.closeAllConnections()
      if (server.listening) await new Promise<void>(resolve => server.close(() => resolve()))
      if (passed) fs.rmSync(root, { recursive: true })
    }
  }
})

test('native parent and inherited helper share the rendered communication prefix on the actual wire', {
  skip: process.env.RH_MANAGED_NATIVE_CODEX ? false : 'requires the closed staging managed-native runtime selector',
  timeout: 100_000,
}, async t => {
  const native = requiredPath('RH_MANAGED_NATIVE_CODEX')
  const catalog = requiredPath('RH_MANAGED_NATIVE_MODEL_CATALOG')
  const fixture = requiredPath('RH_MANAGED_NATIVE_FIXTURE_ROOT')
  const baseline = process.env.RH_MANAGED_NATIVE_MAIL_BASELINE === '1'
  for (const key of ['OPENAI_API_KEY', 'CODEX_API_KEY', 'OPENAI_ACCESS_TOKEN']) assert.equal(Boolean(process.env[key]), false)
  assert.deepEqual(fs.readdirSync(fixture), [])
  const root = fs.mkdtempSync(path.join(fixture, 'mail-fork-'))
  const codexHome = path.join(root, 'home')
  const workspace = path.join(root, 'workspace')
  const cwd = path.join(root, 'app-server')
  for (const dir of [codexHome, workspace, cwd]) fs.mkdirSync(dir, { mode: 0o700 })
  const priorHome = process.env.CODEX_HOME
  const checkpoint = 'STAGING_PUBLIC_MAIL_CHECKPOINT'
  const childTask = 'Report the separately marked STAGING_HELPER_ONLY_COMPONENT.'
  const target = { kind: 'participant', id: 'participant.mail-fork-root' } as const
  const requests: Array<{ thread: string; body: Record<string, any>; compact: boolean }> = []
  let phase = 'initial presentation'
  let completions = 0
  let rootId = ''
  let childId = ''
  let forked = false
  let delivery: 'render' | 'active' | 'held' = 'render'
  let failure: unknown
  let boundary: InstructionFamilyBoundary | undefined
  let passed = false
  const until = async (predicate: () => boolean | Promise<boolean>): Promise<void> => {
    const deadline = Date.now() + 14_000
    while (!await predicate()) {
      if (failure) throw failure
      t.signal.throwIfAborted()
      assert.ok(Date.now() < deadline, 'native mail fixture stalled during ' + phase)
      await new Promise(resolve => setTimeout(resolve, 15))
    }
  }
  const server = http.createServer((req, res) => {
    void (async () => {
      assert.equal(req.method, 'POST')
      assert.equal(req.url, '/v1/responses')
      assert.equal(req.headers.authorization, undefined)
      const chunks: Buffer[] = []
      for await (const chunk of req) chunks.push(Buffer.from(chunk))
      const body = object(JSON.parse(Buffer.concat(chunks).toString('utf8')))
      const thread = req.headers['thread-id']
      assert.ok(typeof thread === 'string' && thread.length > 0)
      assert.equal(thread, body.client_metadata.thread_id)
      assert.equal(body.model, MODEL)
      const compact = body.input.some((item: Record<string, any>) => item.type === 'compaction_trigger')
      requests.push({ thread, body, compact })
      const call = { threadId: thread, sequence: requests.length, body, response: res, answered: false }
      if (thread === rootId && phase === 'native inherited helper' && !forked) {
        forked = true
        answerFamily(call, familyTool(call, 'spawn_agent', { task_name: 'mail_fork', fork_turns: 'all', message: childTask }))
      } else {
        if (thread !== rootId) {
          assert.ok(rootId && forked && (!childId || childId === thread))
          childId = thread
        }
        answerFamily(call, compact ? { type: 'compaction', encrypted_content: checkpoint } : 'Staging turn finished.')
      }
    })().catch(error => { failure = error; res.destroy() })
  })
  server.on('upgrade', (_req, socket) => {
    socket.on('error', () => socket.destroy())
    socket.end('HTTP/1.1 426 Upgrade Required\r\nContent-Length: 0\r\nConnection: close\r\n\r\n')
  })
  const recipient = () => ({ participantId: target.id, executionId: 'mail-fork-original',
    nativeThreadId: rootId || 'not-yet-launched', acceptsInput: true })
  const communications = new ParticipantCommunications(path.join(root, 'communications'), {
    authorize: async () => undefined,
    resolve: async () => recipient(),
    present: async (worker, input, onPrepared) => {
      if (delivery === 'render') return { state: 'accepted' }
      return boundary!.presentParticipantInput(worker.nativeThreadId, input, delivery === 'held' ? { requireHeld: true, onPrepared } : {})
    },
    reconcile: async () => { throw new Error('unexpected mail fixture reconciliation') },
  })
  const send = async (n: number) => {
    const sender = ['A', 'B'][n % 2]
    const author = { participantId: 'participant.fixture-' + sender, executionId: 'execution.fixture-' + sender,
      nativeThreadId: 'thread.fixture-' + sender }
    const body = 'The coefficient at 𝔭' + n + ' is conditional on Γ₀(' + (n + 2) + '). Equality remains open.'
    const result = await communications.execute({ operation: 'send', operation_id: 'mail-fork-' + n, target, body,
      references: [{ owner: 'staging', revision: n + 1 }], attention: 'next_input' }, author)
    const saved = result.communication as ParticipantCommunication
    const attempt = saved.deliveries.at(-1)!
    assert.equal(attempt.outcome.state, 'accepted')
    assert.ok(attempt.presentation)
    return { id: saved.message_id, text: attempt.presentation, original: JSON.parse(attempt.presentation), body }
  }
  type Mail = Awaited<ReturnType<typeof send>>
  type Input = Array<Record<string, any>>
  const find = (input: Input, mail: Mail) => {
    const found = input.flatMap((item, index) => item.type === 'message' && item.role === 'user'
      ? item.content.filter((part: Record<string, any>) => {
        if (part.type !== 'input_text' || typeof part.text !== 'string') return false
        // The first header also names the last row; only the row owns its message ID.
        try { return JSON.parse(part.text.split('\n').at(-1)!).message_id === mail.id } catch { return false }
      }).map((part: Record<string, any>) => ({ item, index, text: part.text as string })) : [])
    assert.equal(found.length, 1, phase + ': one separate user message for ' + mail.id)
    return found[0]! as { item: Record<string, any>; index: number; text: string }
  }
  const sha = (value: unknown) => createHash('sha256').update(JSON.stringify(value)).digest('hex')
  const originalMessages: Mail[] = []
  const stoppedBody = 'Staging save interrupted before submission; its original calculation is attached.'
  const originalRead = { tool: 'rh_mission_organization', arguments: { operation: 'original_operation',
    input: { operation_id: 'fixture-original-calculation' } } }
  const stoppedText = JSON.stringify({ kind: 'stopped_scientific_call', body: stoppedBody, original_read: originalRead })
  const stoppedIndex = (input: Input) => {
    const rows = input.flatMap((item, index) => item.type === 'message' && item.role === 'user'
      && item.content.some((part: Record<string, any>) => part.type === 'input_text' && part.text === stoppedText) ? [index] : [])
    assert.equal(rows.length, 1, 'original stopped-science notice is standalone and byte-exact')
    return rows[0]!
  }
  const ordinary = async (marker: string) => {
    const start = completions
    const result = await boundary!.presentParticipantInput(rootId, { deliveryId: marker, text: marker })
    assert.equal(result.state, 'accepted')
    await until(() => completions > start)
    return requests.filter(q => q.thread === rootId && !q.compact).at(-1)!.body
  }
  try {
    await new Promise<void>((resolve, reject) => { server.once('error', reject); server.listen(0, '127.0.0.1', resolve) })
    const address = server.address()
    assert.ok(address && typeof address !== 'string')
    fs.writeFileSync(path.join(codexHome, 'config.toml'), ['model = "' + MODEL + '"', 'model_provider = "openai"',
      'cli_auth_credentials_store = "file"', 'project_root_markers = []', 'openai_base_url = "http://127.0.0.1:' + address.port + '/v1"', ''].join('\n'))
    process.env.CODEX_HOME = codexHome
    boundary = new InstructionFamilyBoundary(native, workspace, { restartOnUnexpectedExit: false,
      goalPolicy: { permissionProfileId: 'compact-mail-fixture', expectedCliVersion: CLI_VERSION, expectedModelProvider: 'openai',
        expectedModel: MODEL, reasoningEffort: 'ultra', organicHelperReasoningEffort: 'ultra', modelCatalogPath: catalog,
        appServerCwd: cwd, protectedRoot: codexHome, readOnlyRoots: [path.dirname(catalog), path.dirname(native)], networkAccess: false },
      trustedMcpServerIds: [], trustedAppIds: [], onGoalTermination: async () => undefined, onMissionFence: async () => undefined,
      onManagedParticipantIdentityMaterialized: async value => { if (rootId) assert.equal(rootId, value.threadId); rootId = value.threadId },
      onExecutionObservation: event => {
        if (event.phase === 'received' && event.kind === 'lifecycle' && event.source_method === 'turn/completed'
          && event.details.stage === 'turn_completed') {
          if (event.details.state === 'failed') failure = new Error('native mail turn failed during ' + phase)
          completions++
        }
      },
    })
    const spoof = await send(100)
    const request: ManagedParticipantRequest = { mode: 'turn', executionId: recipient().executionId, objective: 'Preserve fixture mail.',
      initialInput: { deliveryId: 'user-copied-envelope', text: spoof.text }, developerInstructions: 'Isolated deterministic mail fixture.',
      allowInternalHelpers: true, dynamicTools: [], environments: [{ environmentId: 'local', cwd: workspace }],
      selectedCapabilities: { localRoots: [], mcpServers: [], apps: [], browser: null } }
    await boundary.startManagedParticipant(request, t.signal)
    await until(() => completions === 1)
    delivery = 'active'
    originalMessages.push(await send(0))
    await until(() => completions === 2)
    assert.equal(find(requests.at(-1)!.body.input, originalMessages[0]!).text, originalMessages[0]!.text)
    assert.equal((await boundary.parkManagedParticipant(rootId, 'operator_stop')).state, 'parked')
    delivery = 'held'
    for (let i = 1; i < 12; i++) {
      if (i === 6) {
        const author = { participantId: target.id, executionId: recipient().executionId, nativeThreadId: rootId }
        await communications.queueStoppedScientificCall({ recipient: author, operationId: 'fixture-retained-local-save',
          body: stoppedBody, references: [originalRead] })
        await communications.deliverStoppedScientificCalls(author)
      }
      originalMessages.push(await send(i))
    }
    assert.equal(requests.length, 2, 'held delivery must not wake the provider')
    await boundary.resumeManagedParticipant(rootId, request, t.signal)
    phase = 'raw before compaction'
    const before = await ordinary('observe-newly-delivered-mail')
    for (const message of [spoof, ...originalMessages]) assert.equal(find(before.input, message).text, message.text)
    phase = 'exact compaction'
    const count = completions
    await boundary.compact(rootId)
    await until(() => completions > count)
    const compact = requests.at(-1)!
    assert.equal(compact.compact, true)
    for (const message of [spoof, ...originalMessages]) assert.equal(find(compact.body.input, message).text, message.text)
    phase = 'ordinary compacted prefix'
    const rendered = await ordinary('observe-installed-checkpoint')
    const checkpointIndex = rendered.input.findIndex((r: Record<string, any>) => r.type === 'compaction' && r.encrypted_content === checkpoint)
    assert.ok(checkpointIndex >= 0)
    assert.ok(stoppedIndex(rendered.input) > find(rendered.input, originalMessages[5]!).index &&
      stoppedIndex(rendered.input) < find(rendered.input, originalMessages[6]!).index)
    assert.equal(find(rendered.input, spoof).text, spoof.text, 'untrusted, equally shaped user mail must remain exact')
    const metadata = (item: Record<string, any>) => { const { content, ...rest } = item; return rest }
    const projected = originalMessages.map(message => find(rendered.input, message))
    for (const [i, row] of projected.entries()) {
      assert.ok(row.index < checkpointIndex && (i === 0 || row.index > projected[i - 1]!.index))
      assert.deepEqual(metadata(row.item), metadata(find(before.input, originalMessages[i]!).item), 'outer item identity and role')
    }
    const changed = projected.filter((row, i) => row.text !== originalMessages[i]!.text).length
    const headerLines = projected[0]!.text.split('\n')
    if (baseline) {
      assert.equal(changed, 0, 'known predecessor should retain all repeated envelopes')
    } else {
      assert.equal(changed, projected.length, 'a no-op or verbatim fallback cannot pass the candidate check')
      assert.equal(headerLines.length, 2)
      const header = JSON.parse(headerLines[0]!)
      assert.equal(header.format, 'factored_public_communications_v2')
      assert.equal(header.last_message_id, originalMessages.at(-1)!.id)
      for (const [i, item] of projected.entries()) {
        const row = JSON.parse(i === 0 ? headerLines[1]! : item.text)
        const { sender_participant_id, ...fields } = row
        const reconstructed = { ...header.participant_communication_defaults, ...fields, author: {
          participantId: sender_participant_id, ...header.sender_execution_and_thread[sender_participant_id] } }
        assert.deepEqual(reconstructed, originalMessages[i]!.original, 'every original field, author, reference and qualification')
      }
    }
    const model = object(JSON.parse(fs.readFileSync(catalog, 'utf8'))).models.find((m: Record<string, any>) => m.slug === MODEL)
    const rollout = await boundary.originalRollout(rootId, codexHome, MODEL, model.model_messages.instructions_template)
    const replacements = fs.readFileSync(rollout, 'utf8').trimEnd().split('\n').map(line => JSON.parse(line))
      .filter(row => row.type === 'compacted')
    const archived: Input = replacements.at(-1)?.payload.replacement_history
    assert.ok(Array.isArray(archived))
    for (const input of [before.input, compact.body.input, archived]) stoppedIndex(input)
    for (const message of [spoof, ...originalMessages]) {
      assert.equal(find(archived, message).text, message.text)
      const exact = await communications.execute({ operation: 'read', message_id: message.id }, recipient())
      assert.equal((exact.communication as ParticipantCommunication).body, message.body)
    }
    delivery = 'active'
    phase = 'fresh mail after checkpoint'
    const n = completions
    const fresh = await send(42)
    await until(() => completions > n)
    const includeFresh = requests.at(-1)!.body
    assert.equal(find(includeFresh.input, fresh).text, fresh.text)
    assert.deepEqual(includeFresh.input.slice(0, checkpointIndex + 1), rendered.input.slice(0, checkpointIndex + 1))
    phase = 'resumed original worker'
    assert.equal((await boundary.parkManagedParticipant(rootId, 'operator_stop')).state, 'parked')
    await boundary.resumeManagedParticipant(rootId, request, t.signal)
    const resumed = await ordinary('observe-resumed-mail')
    assert.deepEqual(resumed.input.slice(0, checkpointIndex + 1), rendered.input.slice(0, checkpointIndex + 1))
    phase = 'native inherited helper'
    const beforeFork = requests.length
    await boundary.presentParticipantInput(rootId, { deliveryId: 'fork-from-checked-prefix', text: 'Start a native inherited fixture helper.' })
    await until(() => requests.slice(beforeFork).some(q => q.thread !== rootId) && requests.slice(beforeFork).filter(q => q.thread === rootId).length >= 2)
    const parentWire = requests.slice(beforeFork).find(q => q.thread === rootId)!.body
    const childWire = requests.slice(beforeFork).find(q => q.thread === childId)!.body
    assert.notEqual(rootId, childId)
    const state = await boundary.readManagedParticipantState(rootId)
    assert.ok(state.internalHelpers?.some(member => member.threadId === childId))
    assert.ok(JSON.stringify(childWire.input).includes(childTask) && !JSON.stringify(parentWire.input).includes(childTask),
      'the two real requests must differ in the helper suffix')
    assert.deepEqual(parentWire.instructions, childWire.instructions, 'top-level base instructions differ')
    assert.deepEqual(parentWire.tools, childWire.tools, 'top-level tool definitions differ')
    const common = (() => {
      let i = 0
      while (i < Math.min(parentWire.input.length, childWire.input.length)
          && JSON.stringify(parentWire.input[i]) === JSON.stringify(childWire.input[i])) i++
      return i
    })()
    const commonField = (key: string) => Object.hasOwn(parentWire, key) && parentWire[key] === childWire[key]
    const affectedEnd = find(parentWire.input, originalMessages.at(-1)!).index
    // Replacing one inherited message must move the measured first difference
    // to that message, even though all system instructions and tools still match.
    const control = structuredClone(childWire.input)
    const touched = find(control, originalMessages[2]!)
    touched.item.content[0].text += ' [deliberate different fixture datum]'
    const controlEnd = parentWire.input.findIndex((item: Record<string, any>, i: number) =>
      JSON.stringify(item) !== JSON.stringify(control[i]))
    const sharedPrefix = JSON.stringify(parentWire.input.slice(0, affectedEnd + 1))
    t.diagnostic(JSON.stringify({ stage: 'fork-comparison', baseline, common, checkpointIndex, affectedEnd,
      parentFirstDifference: parentWire.input[common]?.type, childFirstDifference: childWire.input[common]?.type,
      matching_cache_key: commonField('prompt_cache_key'), parent_rows: originalMessages.map(m => find(parentWire.input, m).index),
      child_rows: originalMessages.map(m => find(childWire.input, m).index) }))
    assert.ok(common > affectedEnd && common > checkpointIndex, 'the actually serialized request prefix must match through all affected mail')
    assert.equal(controlEnd, touched.index, 'a one-body divergence must invalidate the prefix at that row')
    assert.equal(commonField('prompt_cache_key'), true, 'the parent and fork must use the same emitted prompt cache routing key')
    if (process.env.RH_NATIVE_FIXTURE_COUNT_INPUT) {
      const dest = process.env.RH_NATIVE_FIXTURE_COUNT_INPUT
      assert.ok(path.isAbsolute(dest))
      fs.writeFileSync(dest, sharedPrefix, { mode: 0o600, flag: 'wx' })
    }
    for (const m of originalMessages) assert.equal(find(parentWire.input, m).text, find(childWire.input, m).text)
    assert.equal(find(childWire.input, fresh).text, fresh.text)
    assert.equal(find(childWire.input, spoof).text, spoof.text)
    assert.equal(stoppedIndex(childWire.input), stoppedIndex(parentWire.input))
    assert.deepEqual(metadata(parentWire.input[stoppedIndex(parentWire.input)]), metadata(before.input[stoppedIndex(before.input)]))
    const originalBytes = originalMessages.reduce((sum, m) => sum + Buffer.byteLength(m.text), 0)
    const renderedBytes = projected.reduce((sum, r) => sum + Buffer.byteLength(r.text), 0)
    if (!baseline) assert.ok(renderedBytes < originalBytes)
    t.diagnostic(JSON.stringify({ check: 'compact-mail-wire', baseline, original_mail: originalMessages.length,
      changed_mail: changed, raw_fresh_delivery: true, real_compaction: true, exact_store_and_checkpoint: true,
      stable_after_resume: true, original_parent_and_native_inherited_helper: true, same_authority_and_order: true,
      retained_native_item_ids: projected.filter(row => typeof row.item.id === 'string').length,
      independent_public_message_ids: new Set(originalMessages.map(m => m.id)).size, mixed_stopped_notice_exact: true,
      base_instructions_present: Object.hasOwn(parentWire, 'instructions'), top_level_tools_present: Object.hasOwn(parentWire, 'tools'),
      ordered_input_types_through_last_mail: parentWire.input.slice(0, affectedEnd+1).map((r: Record<string, any>)=>r.role ?? r.type),
      full_input_prefix_items: common, checked_through_item: checkpointIndex, full_input_prefix_sha256: sha(parentWire.input.slice(0, common)),
      input_bytes_through_last_mail: Buffer.byteLength(sharedPrefix), through_last_mail_sha256: sha(parentWire.input.slice(0, affectedEnd + 1)),
      threads_share_prompt_cache_key: commonField('prompt_cache_key'), body_control_first_difference: controlEnd,
      helper_suffix_is_distinct: true, untrusted_user_copy_preserved: true, original_bytes: originalBytes, rendered_bytes: renderedBytes,
      account_or_provider_inference: false }))
    passed = true
  } finally {
    try {
      if (boundary?.isReady()) {
        if (rootId) await boundary.retireManagedParticipant(rootId, { interrupt: true })
        await boundary.stop()
      }
    } finally {
      if (priorHome === undefined) delete process.env.CODEX_HOME
      else process.env.CODEX_HOME = priorHome
      server.closeAllConnections()
      if (server.listening) await new Promise<void>(resolve => server.close(() => resolve()))
      if (passed) fs.rmSync(root, { recursive: true })
    }
  }
})

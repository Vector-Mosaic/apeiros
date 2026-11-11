/**
 * Staging-only, credentialless qualification of Host release rebinding against
 * the pinned native App Server. Held recovery admits no inference. One explicit
 * repaired-Goal activation receives a scripted response from the private loopback
 * endpoint, without provider credentials or external model work. Native startup
 * WebSocket setup is refused without accepting a WebSocket.
 * The staging runner supplies the three RH_MANAGED_NATIVE_* selectors and owns
 * the private network namespace and authenticated existing native product.
 */
import assert from 'node:assert/strict'
import { createHash } from 'node:crypto'
import fs from 'node:fs'
import http from 'node:http'
import path from 'node:path'
import type { Duplex } from 'node:stream'
import test from 'node:test'

import {
  CodexAppServerBoundary,
  ManagedParticipantRecoveryPreflightError,
  boundaryErrorLogFields,
  type CodexAppServerBoundaryOptions,
  type ManagedParticipantClosedCustody,
  type ManagedParticipantItemPage,
  type ManagedParticipantMaterializedIdentity,
  type ManagedParticipantRequest,
  type ManagedParticipantState,
  type ThreadGoal,
} from '../../../packages/codex-thread-core/dist/index.js'
import { effectiveParticipantInstructions, resolveParticipantInstructions } from './participant-instructions.js'
import { participantRuntimeHelperAuthorityText } from './participant-runtime-policy.js'
import { participantGoalObjective } from './participant-host.js'

const MODEL = 'gpt-6-astra'
const CLI_VERSION = '0.153.4'
const CATALOG = 'systems/workstation_control/services/rh-mission-host/assets/codex-model-catalog.0.153.4.json'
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

async function history(boundary: ObservedBoundary, threadId: string, signal: AbortSignal): Promise<ManagedParticipantItemPage['data']> {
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
    const originalContext = fixtureContextSnapshot(rolloutPath, codexHome, started.threadId, request.initialContextText!)
    const oldCustodyId = parked.participant.control!.custodyId
    const originalGoal = structuredClone(parked.participant.goal)
    const beforeClose = original.boundary.methods.length
    await close(original)
    assert.equal(original.boundary.methods.slice(beforeClose).some(method =>
      ['thread/goal/set', 'thread/goal/clear', 'thread/archive', 'turn/interrupt'].includes(method)), false)
    assert.deepEqual(fixtureContextSnapshot(rolloutPath, codexHome, started.threadId, request.initialContextText!), originalContext)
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
    assert.equal(recovered.boundary.resumeInstructions.length, 1)
    assert.ok(recovered.boundary.resumeInstructions[0]!.includes(currentMarker))
    assert.ok(recovered.boundary.resumeInstructions[0]!.includes('One organic helper generation per participant'))
    assert.deepEqual(await history(recovered.boundary, started.threadId, t.signal), originalHistory)
    phase = 'verify_recovered_retained_context'
    assert.equal(await recovered.boundary.fixtureRolloutPath(started.threadId), rolloutPath)
    assert.deepEqual(fixtureContextSnapshot(rolloutPath, codexHome, started.threadId, request.initialContextText!), originalContext)
    assert.equal(recovered.boundary.methods.filter(method => method === 'thread/resume').length, 1)
    assert.ok(recovered.boundary.methods.indexOf('thread/read') < recovered.boundary.methods.indexOf('thread/goal/get'))
    assert.ok(recovered.boundary.methods.indexOf('thread/goal/get') < recovered.boundary.methods.indexOf('thread/resume'))
    assert.equal(recovered.boundary.methods.some(method =>
      ['thread/start', 'thread/inject_items', 'thread/goal/set', 'thread/goal/clear', 'thread/archive', 'turn/start', 'turn/interrupt'].includes(method)), false)
    assert.equal(recovered.boundary.actions.includes('release'), false)
    assertNoInferenceRequests()
    assert.equal((await recovered.boundary.parkManagedParticipant(started.threadId, 'operator_stop')).state, 'parked')
    await close(recovered)
    assert.deepEqual(fixtureContextSnapshot(rolloutPath, codexHome, started.threadId, request.initialContextText!), originalContext)
    assertNoInferenceRequests()
    assert.equal(scriptedRequests, 0)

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
      const state = await longRecovered.boundary.readManagedParticipantState(longIdentity.threadId, t.signal)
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
      return true
    })
    assert.deepEqual(activations, ['recover', 'resume'])
    assert.equal(longRecovered.boundary.methods.filter(method => method === 'thread/resume').length, 1)
    assert.equal(longRecovered.boundary.methods.includes('thread/inject_items'), false)
    assert.equal((await longRecovered.boundary.parkManagedParticipant(longIdentity.threadId, 'operator_stop')).state, 'parked')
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

/**
 * Staging-only, credentialless qualification of Host release rebinding against
 * the pinned native App Server. The loopback endpoint rejects all inference;
 * the successful path must make zero ordinary HTTP/inference requests, including
 * seeding. Native startup WebSocket setup is refused without accepting a WebSocket.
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
import { rebindParticipantInstructions, resolveParticipantInstructions } from './participant-instructions.js'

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
  private seedReleasePermitted = false
  private seedReleaseSubmitted = false

  protected override request(method: string, params: unknown, signal?: AbortSignal, phase?: string): Promise<any> {
    this.methods.push(method)
    const input = object(params)
    // There is no scientific or scripted model work in this fixture. The sole
    // release is the checked empty-origin seed below, before any Goal exists.
    assert.notEqual(method, 'turn/start')
    if (method === 'thread/goal/set') assert.equal(input.status, 'paused')
    if (method === 'thread/managed/control') {
      this.actions.push(String(input.action))
      if (input.action === 'release') {
        assert.equal(this.seedReleasePermitted, true)
        assert.equal(this.seedReleaseSubmitted, false)
        this.seedReleaseSubmitted = true
      }
    }
    return super.request(method, params, signal, phase)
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

test('native held Role1 recovers across equal-content release paths without inference or initial replay', {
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
    refused_websocket_setups: refusedWebsocketSetups, unexpected_websocket_setups: unexpectedWebsocketSetups,
    request_metadata: providerRequestMetadata.slice() })
  const assertNoInferenceRequests = (): void => {
    assert.equal(ordinaryHttpRequests, 0)
    assert.equal(unexpectedWebsocketSetups, 0)
  }
  let passed = false
  let primaryFailure: Record<string, unknown> | null = null
  const owned: Array<{ boundary: ObservedBoundary; threadId: string | null; closed: boolean; closes: number }> = []
  const methodTrail = () => owned.map((holder, index) => ({ boundary: index,
    has_thread: holder.threadId !== null, closed: holder.closed, physical_closes: holder.closes,
    methods: holder.boundary.methods.filter(method => SAFE_DIAGNOSTIC_METHODS.has(method)).slice(-32) }))
  const until = async (predicate: () => boolean): Promise<void> => {
    const deadline = Date.now() + 5_000
    while (!predicate()) {
      t.signal.throwIfAborted()
      assert.ok(Date.now() < deadline, 'native physical closure was not observed')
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
      path.join(INSTRUCTIONS, 'executive', 'role1', 'AGENTS.md'), CATALOG]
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
    server = http.createServer((request, response) => {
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
    const make = (release: string, onIdentity: NonNullable<CodexAppServerBoundaryOptions['onManagedParticipantIdentityMaterialized']>) => {
      const holder = { boundary: null as unknown as ObservedBoundary, threadId: null as string | null, closed: false, closes: 0 }
      holder.boundary = new ObservedBoundary(native, workspace, {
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
    const rebound = rebindParticipantInstructions(request, 'role1', releaseB)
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
    passed = true
    t.diagnostic('Real pinned native Role1 Goal and exact original pre-turn Context survived held physical closure and equivalent release-path rebinding; all original native response records and the separate turn projection remained unchanged. Old-path validation rejected before native thread access, positive recovery retained exact identity and restored closed custody, and the entire fixture made zero ordinary HTTP/inference requests. Refused native startup WebSocket setups: ' + refusedWebsocketSetups + '.')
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

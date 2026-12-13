import assert from 'node:assert/strict'
import { spawnSync } from 'node:child_process'
import { createHash, randomUUID } from 'node:crypto'
import fs from 'node:fs'
import http from 'node:http'
import net from 'node:net'
import os from 'node:os'
import path from 'node:path'
import test from 'node:test'
import { fileURLToPath, pathToFileURL } from 'node:url'

import type { ManagedParticipantRequest, ManagedParticipantState, ManagedParticipantIdentity, ManagedParticipantClosedCustody,
  ManagedParticipantAdmittedToolCall, ManagedParticipantCommand, GoalEpochOperationContext } from '../../../packages/codex-thread-core/dist/index.js'
import { CodexAppServerBoundary } from '../../../packages/codex-thread-core/dist/index.js'
import { projectNativeObservation } from '../../../packages/codex-thread-core/dist/native-observation.js'
import { PINNED_MODEL, PINNED_MODEL_PROVIDER, PINNED_REASONING_EFFORT, PINNED_CODEX_CLI_VERSION, PINNED_MODEL_CATALOG_RELATIVE_PATH,
  acquireRuntimeLock, type MissionHostConfig, type MissionModelProjection } from './config.js'
import { probeMissionSandbox, runMissionHostProcess } from './main.js'
import { BSD_PROJECT_ID, scientificProject } from './scientific-project.js'
import { MissionBridgeError, PythonMissionBridge, type JsonObject } from './mission-bridge.js'
import { fixtureBridgePython, initializeParticipantWorkspace, resolvePythonExecutable, shellQuote } from './participant-bridge.fixture.js'
import { ParticipantStateStore } from './participant-state.js'
import { CalculationDeployment } from './participant-calculation-deployment.js'
import { ParticipantCalculations, calculationInlineCommand, calculationPlanDigest, type CalculationPlan } from './participant-calculations.js'
import { createParticipantRuntime, type ParticipantRuntime } from './participant-runtime.js'
import { ParticipantControl } from './participant-control.js'
import type { ParticipantTimings } from './participant-timing.js'
import type { ParticipantBoundaryFactory, ParticipantBoundaryCallbacks, ParticipantNativeExecution } from './participant-host.js'
import { readRhObservationRows, readRhObservationContent } from './observation-store.js'

const SOURCE_ROOT = path.resolve(path.dirname(fileURLToPath(import.meta.url)), '../../../../..')
const processOptions = { skip: process.platform !== 'linux', timeout: 120_000 }
const object = (value: unknown): JsonObject => {
  assert.ok(value !== null && typeof value === 'object' && !Array.isArray(value))
  return value as JsonObject
}
const deferred = () => {
  let resolve!: () => void
  const promise = new Promise<void>(accept => { resolve = accept })
  return { promise, resolve }
}

/** Only native/model execution is controlled. Core, the Python worker, Runtime,
 * participant state, observation writer, control socket and process lease are real. */
class ControlledParticipants implements ParticipantBoundaryFactory {
  readonly records = new Map<string, { request: ManagedParticipantRequest; threadId: string; custodyId: string; held: boolean }>()
  readonly activations: Array<{ executionId: string; kind: 'initial' | 'resume' }> = []
  readonly recoveries: string[] = []
  readonly parked: string[] = []
  readonly operatorInputs: Array<{ threadId: string; deliveryId: string; text: string }> = []
  readonly replayInputs = new Map<string, string>()
  readonly policies: Array<{ threadId: string; custodyId: string; text: string }> = []
  observeBeforeRelease = false
  readonly closed: string[] = []
  readonly closedCustodies = new Map<string, ManagedParticipantClosedCustody>()
  closeStarted = 0
  closeBarrier: ReturnType<typeof deferred> | null = null
  commandAdmitted = false
  calculationCommand?: string
  leaderExited = false
  descendantsSettled = false
  goalComplete = false
  heldUnfinishedTurn = false
  uncollectedCell = false
  cellFinished = false
  readonly cellPolls: string[] = []
  readonly cellAcknowledgments: string[] = []
  nativeStateReads = 0
  private readonly callbacks = new Map<string, ParticipantBoundaryCallbacks>()
  private readonly admittedRegistrations = new Map<string, ManagedParticipantAdmittedToolCall>()
  private threadSequence = 0

  settle(): void { this.leaderExited = true; this.descendantsSettled = true; this.cellFinished = true }

  replayParticipant(executionId: string) {
    const entry = this.records.get(executionId), callbacks = this.callbacks.get(executionId)
    assert.ok(entry && callbacks && !entry.held)
    return { executionId, threadId: entry.threadId, mode: entry.request.mode, callbacks }
  }

  notifyChanged(executionId: string): void {
    const entry = this.records.get(executionId)
    assert.ok(entry)
    this.callbacks.get(executionId)!.onParticipantInputOpportunity({ executionId, threadId: entry.threadId, mode: entry.request.mode })
  }

  async invokeTool(executionId: string, tool: 'rh_mission' | 'rh_mission_calculation' | 'rh_mission_organization' | 'rh_mission_message', input: JsonObject,
    callId: string = randomUUID()) {
    const entry = this.records.get(executionId)
    assert.ok(entry)
    const turnId = 'fixture-calculation-turn'
    const context = { signal: new AbortController().signal, rootThreadId: entry.threadId, callerThreadId: entry.threadId,
      parentThreadId: null, depth: 0, turnId, status: 'root', grantId: null, assignmentId: null,
      executionId, mode: entry.request.mode } as GoalEpochOperationContext
    const registering = tool === 'rh_mission_calculation' && (input.action === 'register' || input.action === 'launch')
    if (registering) {
      assert.equal(this.admittedRegistrations.has(executionId), false)
      this.admittedRegistrations.set(executionId, { turnId, callId, toolName: tool, handler: 'dynamic' })
    }
    try {
      const output = await this.callbacks.get(executionId)!.onDynamicToolCall({ threadId: entry.threadId, turnId,
        callId, tool, namespace: null, arguments: input }, context)
      assert.equal(output.contentItems.length, 1)
      const body = object(JSON.parse(output.contentItems[0]!.text))
      return output.nativeCalculationLaunch ? { success: output.success, body, directive: output.nativeCalculationLaunch } : { success: output.success, body }
    } finally {
      if (registering) this.admittedRegistrations.delete(executionId)
    }
  }

  private state(executionId: string): ManagedParticipantState {
    const entry = this.records.get(executionId)
    assert.ok(entry, 'native execution must have its original materialization')
    const unresolved = this.commandAdmitted && (!this.leaderExited || !this.descendantsSettled)
    const registration = this.admittedRegistrations.get(executionId)
    const admittedToolCalls: ManagedParticipantAdmittedToolCall[] = []
    if (unresolved) admittedToolCalls.push({ turnId: 'original-turn', callId: 'original-command', toolName: 'exec_command', handler: 'other' })
    if (registration) admittedToolCalls.push(registration)
    const parked = entry.held && !registration
    const commands: ManagedParticipantCommand[] = this.commandAdmitted ? [{ itemId: 'original-command', turnId: 'original-turn', processId: 'original-process',
      status: this.leaderExited ? 'completed' : 'inProgress', exitCode: this.leaderExited ? 0 : null,
      descendantStatus: this.descendantsSettled ? 'settled' : 'unestablished' }] : []
    if (this.heldUnfinishedTurn) commands.push({ itemId: 'declined-command', turnId: 'held-unfinished-turn', processId: null,
      status: 'declined', exitCode: null, descendantStatus: 'unestablished' })
    return {
      executionId, threadId: entry.threadId, mode: entry.request.mode,
      goal: { threadId: entry.threadId, objective: entry.request.objective, status: this.goalComplete ? 'complete' : parked ? 'paused' : 'active',
        tokensUsed: 0, timeUsedSeconds: 0, createdAt: 1, updatedAt: 1 },
      threadStatus: 'idle', activeTurnId: entry.held && this.heldUnfinishedTurn ? 'held-unfinished-turn' : null, descendants: [], nativeMaterialObservations: [],
      freshness: 'fresh', observedAt: new Date().toISOString(), readErrors: [],
      lifecycle: parked ? unresolved || this.uncollectedCell ? 'parking' : 'suspended' : 'active', pendingOwnerOperations: 0, uncertainInputs: [],
      commandCoverage: 'connection_lifetime', latestTurn: null,
      commands,
      control: { executionId, custodyId: entry.custodyId, commandSequence: this.commandAdmitted ? 1 : 0,
        held: entry.held, admittedTools: admittedToolCalls.length, activeInference: 0, admittedToolCalls,
        unresolvedCodeModeExecutions: this.uncollectedCell ? [{ turnId: 'original-turn', callId: 'original-cell-call', cellId: 'original-cell' }] : [],
        activeOwnerOperations: 0, blockedTools: 0, waitingInference: 0 },
    }
  }

  create(workspaceRoot: string, callbacks: ParticipantBoundaryCallbacks): ParticipantNativeExecution {
    let executionId: string | null = null
    const custodyId = `fixture-native-session-${randomUUID()}`
    const cellReceipts = new Map<string, { turnId: string; callId: string; cellId: string; acknowledged: boolean }>()
    const current = () => { assert.ok(executionId); return this.state(executionId) }
    const materialize = async (request: ManagedParticipantRequest, activation: 'initial' | 'resume' | 'recover', expectedThread?: string): Promise<ManagedParticipantIdentity> => {
      executionId = request.executionId
      this.callbacks.set(executionId, callbacks)
      let entry = this.records.get(executionId)
      if (!entry) {
        assert.equal(activation, 'initial', 'recovery cannot invent another native participant')
        const threadId = `01900000-0000-7000-8000-${String(++this.threadSequence).padStart(12, '0')}`
        entry = { request, threadId, custodyId, held: true }
        this.records.set(executionId, entry)
      }
      if (expectedThread) assert.equal(entry.threadId, expectedThread)
      entry.custodyId = custodyId
      const identity = { executionId, threadId: entry.threadId, mode: request.mode }
      const refreshed = await callbacks.onManagedParticipantIdentityMaterialized({ ...identity, workspaceRoot, activation, custodyId, objective: request.objective })
      entry.request = { ...request, ...(refreshed?.objective ? { objective: refreshed.objective } : {}),
        ...(refreshed?.initialContextText === undefined ? {} : { initialContextText: refreshed.initialContextText ?? undefined }) }
      if (activation === 'recover') this.recoveries.push(executionId)
      else {
        if (this.observeBeforeRelease) {
          assert.equal(entry.held, true)
          await callbacks.onManagedParticipantBeforeRelease({ ...identity, custodyId })
        }
        entry.held = false
        this.activations.push({ executionId, kind: activation })
        for (const row of projectNativeObservation({ method: 'item/completed', params: {
          threadId: entry.threadId, turnId: 'fixture-opening-turn',
          item: { id: `${activation}-${this.activations.length}`, type: 'agentMessage', phase: 'commentary',
            text: `Controlled ${activation} participant expressed observation; this is not a mathematical result.` },
        } }, { rootThreadId: entry.threadId, parentThreadId: null, depth: 0, receiptId: randomUUID(), receivedAt: new Date().toISOString() })) {
          callbacks.onExecutionObservation({ ...row, phase: 'received', caused_by: null })
        }
      }
      return identity
    }
    const unexpected = async (): Promise<never> => { throw new Error('Unexpected native action in process lifecycle fixture') }
    return {
      start: async () => undefined,
      stop: async () => {
        if (executionId !== null) {
          assert.equal(this.commandAdmitted && (!this.leaderExited || !this.descendantsSettled), false,
            'owner close must not discard an admitted native command or its descendants')
          assert.equal(this.uncollectedCell, false, 'owner close must not discard an uncollected Code Mode result')
          this.closeStarted++
          await this.closeBarrier?.promise
          this.closed.push(executionId)
        }
      },
      waitForFatalBoundaryFence: async () => undefined,
      startManagedParticipant: request => materialize(request, 'initial'),
      resumeManagedParticipant: (threadId, request) => materialize(request, 'resume', threadId),
      recoverManagedParticipant: async (threadId, request) => { await materialize(request, 'recover', threadId); return current() },
      findMaterializedManagedParticipant: async request => {
        const original = this.records.get(request.executionId)
        return original ? { executionId: request.executionId, threadId: original.threadId, mode: original.request.mode } : null
      },
      readManagedParticipantState: async threadId => { this.nativeStateReads++; const actual = current(); assert.equal(actual.threadId, threadId); return actual },
      restoreClosedManagedCustody: (threadId, records) => {
        const actual = current()
        assert.equal(threadId, actual.threadId)
        for (const record of records) {
          assert.equal(record.executionId, actual.executionId)
          assert.equal(record.nativeThreadId, actual.threadId)
          assert.ok(record.finalCommandSequence === null || (Number.isSafeInteger(record.finalCommandSequence) && record.finalCommandSequence >= 0))
          assert.ok(record.commands.every(command => (command.status === 'declined' && command.processId === null)
            || (['completed', 'failed'].includes(command.status) && command.descendantStatus === 'settled')))
          const prior = this.closedCustodies.get(record.custodyId)
          if (prior) assert.deepEqual(record, prior, 'a restored closed custody remains its exact original source')
          else this.closedCustodies.set(record.custodyId, structuredClone(record))
        }
        // Retained closed evidence does not create a live command or Session.
      },
      captureManagedCommandScope: async threadId => {
        const actual = current()
        assert.equal(threadId, actual.threadId)
        return { executionId: actual.executionId, custodyId, commandSequence: actual.control!.commandSequence }
      },
      listManagedCommands: async (threadId, request) => {
        const actual = current()
        assert.equal(threadId, actual.threadId)
        assert.equal(request.custodyId, custodyId)
        if (request.expectedSourceCommand !== undefined) assert.equal(request.expectedSourceCommand, this.calculationCommand)
        const through = request.throughCommandSequence ?? actual.control!.commandSequence
        assert.ok(request.afterCommandSequence <= through && through <= actual.control!.commandSequence)
        const commands = actual.commands.filter(command => command.processId !== null)
          .map((command, index) => ({ ...command, processId: command.processId!, commandSequence: index + 1,
            cwd: workspaceRoot, sourceCommandMatches: request.expectedSourceCommand === undefined ? null
              : request.expectedSourceCommand === this.calculationCommand }))
          .filter(command => command.commandSequence > request.afterCommandSequence && command.commandSequence <= through)
          .slice(0, request.limit ?? 100)
        const next = commands.at(-1)?.commandSequence ?? request.afterCommandSequence
        return { executionId: actual.executionId, custodyId, afterCommandSequence: request.afterCommandSequence,
          throughCommandSequence: through, nextAfterCommandSequence: next, hasMore: next < through, commands }
      },
      parkManagedParticipant: async threadId => {
        const actual = current()
        assert.equal(actual.threadId, threadId)
        this.records.get(actual.executionId)!.held = true
        this.parked.push(actual.executionId)
        const participant = current()
        return { state: participant.control!.admittedTools === 0 && participant.control!.unresolvedCodeModeExecutions.length === 0 ? 'parked' : 'retained_execution', participant }
      },
      holdManagedParticipant: async () => { const actual = current(); this.records.get(actual.executionId)!.held = true; return current().control! },
      releaseManagedParticipant: async () => { const actual = current(); this.records.get(actual.executionId)!.held = false; return current().control! },
      readCapacity: async () => ({ observedAt: new Date().toISOString(), accountId: 'isolated-fixture-account', modelAcceptance: 'unverified',
        buckets: [{ limitId: 'codex', limitName: 'Codex', primary: { usedPercent: 0, windowDurationMins: 300, resetsAt: null },
          secondary: null, rateLimitReachedType: null, spendControlReached: false, credits: null, individualLimit: null }] }),
      controlManagedCodeMode: async (threadId, operation) => {
        const actual = current()
        assert.equal(threadId, actual.threadId)
        assert.equal(operation.custodyId, custodyId)
        const identity = { executionId: actual.executionId, custodyId, operationId: operation.operationId }
        let receipt = cellReceipts.get(operation.operationId)
        if (operation.action === 'poll' && !receipt) {
          assert.equal(this.uncollectedCell, true)
          receipt = { turnId: operation.turnId, callId: operation.callId, cellId: operation.cellId, acknowledged: false }
          cellReceipts.set(operation.operationId, receipt)
          this.cellPolls.push(operation.operationId)
        }
        if (!receipt) return { ...identity, state: 'absent', reason: 'fixture_operation_not_dispatched', result: null }
        assert.deepEqual([operation.turnId, operation.callId, operation.cellId], [receipt.turnId, receipt.callId, receipt.cellId])
        if (operation.action === 'acknowledge') {
          assert.equal(this.cellFinished, true, 'only an actual terminal fixture receipt may be acknowledged')
          if (!receipt.acknowledged) this.cellAcknowledgments.push(operation.operationId)
          receipt.acknowledged = true
          this.uncollectedCell = false
        }
        return { ...identity, state: this.cellFinished ? 'completed' : 'pending', reason: null,
          result: this.cellFinished ? { turnId: receipt.turnId, callId: receipt.callId, cellId: receipt.cellId,
            source: 'live', terminal: true, acknowledged: receipt.acknowledged,
            runtimeResponse: { content: [{ type: 'text', text: 'Controlled terminal cell result; not scientific evidence.' }], isError: false } } : null }
      },
      listManagedParticipantItems: unexpected, listRetainedParticipantItems: unexpected,
      presentParticipantInput: async (threadId, input, options) => {
        const actual = current()
        assert.equal(threadId, actual.threadId)
        if (this.observeBeforeRelease && input.inputKind === 'runtime_policy') {
          assert.equal(actual.control!.held, true)
          const nativeItemId = randomUUID()
          await options!.onPrepared!({ version: 1, threadId, executionId: actual.executionId, custodyId,
            deliveryId: input.deliveryId, nativeItemId, sourceName: 'fixture.jsonl', byteOffset: 0,
            nextOrdinal: this.policies.length + 1, inputKind: 'runtime_policy' })
          this.policies.push({ threadId, custodyId, text: input.text })
          return { state: 'accepted', deliveryId: input.deliveryId, nativeTurnId: null, nativeInputId: nativeItemId, reason: null }
        }
        assert.equal(actual.control!.held, false)
        const message = object(JSON.parse(input.text)), author = object(message.author)
        if (message.kind === 'participant_communication' && author.participantId === 'p.replay-sender') {
          const nativeItemId = randomUUID()
          await options!.onPrepared!({ version: 1, threadId, executionId: actual.executionId, custodyId,
            deliveryId: input.deliveryId, nativeItemId, sourceName: 'fixture.jsonl', byteOffset: 0,
            nextOrdinal: this.replayInputs.size + 1 })
          assert.ok(typeof message.message_id === 'string' && typeof message.body === 'string')
          assert.equal(this.replayInputs.has(message.message_id), false, 'same message was presented twice')
          this.replayInputs.set(message.message_id, message.body)
          return { state: 'accepted', deliveryId: input.deliveryId, nativeTurnId: null, nativeInputId: nativeItemId, reason: null }
        }
        assert.equal(author.owner, 'mission_operator')
        this.operatorInputs.push({ threadId, deliveryId: input.deliveryId, text: input.text })
        return { state: 'accepted', deliveryId: input.deliveryId, nativeTurnId: 'fixture-steered-turn', nativeInputId: null, reason: null }
      },
      controlManagedCommand: async (threadId, operation) => {
        if (!this.calculationCommand || operation.action !== 'poll') return unexpected()
        const actual = current()
        assert.equal(threadId, actual.threadId)
        assert.equal(operation.expectedSourceCommand, this.calculationCommand)
        const command = actual.commands[0]
        assert.ok(command?.processId)
        assert.equal(command.itemId, operation.itemId)
        assert.equal(command.processId, operation.processId)
        return { executionId: actual.executionId, custodyId, operationId: operation.operationId, state: 'completed', reason: null,
          result: { itemId: command.itemId, processId: command.processId, turnId: command.turnId,
            output: '', totalOutputBytes: 0, omittedOutputBytes: 0, outputScope: 'retained_head_tail_snapshot',
            exited: this.leaderExited, exitCode: command.exitCode, controlApplied: false, descendantStatus: command.descendantStatus,
            error: null, snapshotMode: 'current', sourceCommandMatches: true } }
      },
      reconcileParticipantInput: unexpected, suspendManagedParticipant: unexpected, retireManagedParticipant: unexpected,
    }
  }
}

function projection(value: unknown): MissionModelProjection {
  const source = object(value), usage = object(source.usage)
  assert.equal(source.semantic_request_schema_version, 'mathematical_research.mission_semantic_request.v1')
  return { inputSchema: object(source.input_schema), semanticRequestSchemaVersion: 'mathematical_research.mission_semantic_request.v1',
    usageIndex: object(usage.index), operationGuides: object(usage.operation_guides) as Record<string, JsonObject> }
}

async function missing(filename: string): Promise<void> { await assert.rejects(fs.promises.lstat(filename), { code: 'ENOENT' }) }

async function waitFor(check: () => boolean | Promise<boolean>, description: string, failure?: () => unknown): Promise<void> {
  const deadline = Date.now() + 60_000
  while (!await check()) {
    const error = failure?.()
    if (error) throw error
    assert.ok(Date.now() < deadline, `Timed out waiting for ${description}`)
    await new Promise(resolve => setTimeout(resolve, 20))
  }
}

interface PreviousHost {
  repoRoot: string
  releaseSha: string
  calculationIdentity: string | null
  serviceEntrypointPath: string
  run: typeof runMissionHostProcess
  bridgeError: typeof MissionBridgeError
}

/** Use the actual preceding Host with the same isolated test
 * principal, workspace and provider boundary. A selector is a sibling release
 * SHA, never an executable path. Both products are installed by the operator. */
async function previousInstalledHost(releaseSha: string): Promise<PreviousHost> {
  assert.equal(os.hostname(), 'staging.example.invalid')
  assert.match(releaseSha, /^[0-9a-f]{40}$/)
  assert.match(path.basename(SOURCE_ROOT), /^[0-9a-f]{40}$/)
  assert.notEqual(releaseSha, path.basename(SOURCE_ROOT))
  const repoRoot = path.join(path.dirname(SOURCE_ROOT), releaseSha)
  const relative = path.relative(SOURCE_ROOT, fileURLToPath(new URL('./main.js', import.meta.url)))
  const serviceEntrypointPath = path.join(repoRoot, relative)
  for (let dir = path.dirname(serviceEntrypointPath); dir !== '/'; dir = path.dirname(dir)) {
    const stat = await fs.promises.lstat(dir)
    assert.ok(stat.isDirectory() && stat.uid === 0 && (stat.mode & 0o022) === 0)
    if (dir === repoRoot || dir.startsWith(repoRoot + '/')) assert.equal(stat.mode & 0o7777, 0o555)
  }
  const sealed = async (name: string) => {
    const filename = path.join(repoRoot, name), stat = await fs.promises.lstat(filename)
    assert.ok(stat.isFile() && stat.uid === 0 && stat.nlink === 1 && [0o444, 0o555].includes(stat.mode & 0o7777))
    return fs.promises.readFile(filename)
  }
  const envelope = object(JSON.parse((await sealed('built-artifact.json')).toString()))
  assert.equal(envelope.schema_version, 'wc.rh_mission_built_installation.v1')
  const manifest = object(envelope.manifest)
  assert.equal(manifest.schema_version, 'wc.rh_mission_built_artifact.v1')
  assert.equal(manifest.release_sha, releaseSha)
  const check = async (name: string) => {
    const record = (manifest.entries as JsonObject[]).find(item => item.path === name)
    assert.equal(record?.type, 'file')
    const body = await sealed(name)
    assert.equal(calculationHash(body), 'sha256:' + record!.sha256)
    return body
  }
  const record = object(JSON.parse((await check('.vector-mosaic-rh-mission-release.json')).toString()))
  assert.equal(record.schema_version, 'wc.rh_mission_host_release.v1')
  assert.equal(record.service_package, '@workstation-control/rh-mission-host')
  assert.equal(record.release_sha, releaseSha)
  const packagePath = 'native/research-calculation/manifest.json'
  const calculationIdentity = (manifest.entries as JsonObject[]).some(item => item.path === packagePath)
    ? calculationHash(await check(packagePath)) : null
  await check(relative)
  const run = (await import(pathToFileURL(serviceEntrypointPath).href) as typeof import('./main.js')).runMissionHostProcess
  const bridge = path.join(path.dirname(serviceEntrypointPath), 'mission-bridge.js')
  const bridgeError = (await import(pathToFileURL(bridge).href) as typeof import('./mission-bridge.js')).MissionBridgeError
  assert.notEqual(run, runMissionHostProcess)
  return { repoRoot, releaseSha, calculationIdentity, serviceEntrypointPath, run, bridgeError }
}

async function fixture(context: test.TestContext, blockInitialization = false, installedRecoveryRelease?: string, bsd = false,
  fixtureParent?: string, previous?: PreviousHost) {
  // These Linux process cases exercise a real pathname socket. The staging
  // recipe's long TMPDIR would exceed sun_path before the socket filename.
  const root = await fs.promises.mkdtemp(path.join(fixtureParent ?? (process.platform === 'linux' ? '/tmp' : os.tmpdir()), 'rh-participant-process-'))
  let cleanup = async () => { await fs.promises.rm(root, { recursive: true, force: true }) }
  context.after(() => cleanup())
  const runtimeDir = path.join(root, 'runtime'), goalsRoot = path.join(root, 'goals'), codexHome = path.join(root, 'codex-home')
  for (const directory of [runtimeDir, goalsRoot, codexHome]) await fs.promises.mkdir(directory, { mode: 0o700 })
  const python = resolvePythonExecutable(SOURCE_ROOT)
  const nativeRecovery = installedRecoveryRelease !== undefined
  const releaseSha = installedRecoveryRelease ?? (bsd && /^[a-f0-9]{40}$/.test(path.basename(SOURCE_ROOT)) ? path.basename(SOURCE_ROOT) : 'a'.repeat(40))
  const missionWorkspaceRoot = nativeRecovery ? path.join(root, 'recovery', 'workspace') : path.join(root, 'mission')
  if (nativeRecovery) await fs.promises.mkdir(path.dirname(missionWorkspaceRoot), { mode: 0o700 })
  const projectId = bsd ? 'project.birch_swinnerton_dyer' : 'project.riemann_hypothesis'
  const missionId = bsd ? 'mission.example.bsd.fixture1' : (nativeRecovery ? 'mission.1' : `mission.process.${randomUUID()}`)
  const projectionPath = path.join(root, 'model-projection.json')
  const ownerProjection = initializeParticipantWorkspace(python, missionWorkspaceRoot, projectId, missionId,
    previous?.releaseSha ?? releaseSha, projectionPath, nativeRecovery, previous?.repoRoot ?? SOURCE_ROOT)
  if (previous) {
    assert.equal(projectId, BSD_PROJECT_ID)
    // The retained native tool interface must be identical at both ends.
    for (const ownerRoot of [previous.repoRoot, SOURCE_ROOT]) {
      const installed = path.join(ownerRoot, scientificProject(projectId).projectionName)
      assert.deepEqual(JSON.parse(await fs.promises.readFile(installed, 'utf8')), ownerProjection)
    }
  }
  const probe = path.join(root, 'native-probe')
  await fs.promises.writeFile(probe, '#!/bin/sh\nexit 0\n', { mode: 0o700 })
  const entered = path.join(root, 'initialization-entered'), release = path.join(root, 'release-initialization')
  const pythonPath = await fixtureBridgePython(root, SOURCE_ROOT, python, blockInitialization ? { entered, release } : undefined)
  const config: MissionHostConfig = {
    repoRoot: SOURCE_ROOT, releaseSha, serviceEntrypointPath: fileURLToPath(new URL('./main.js', import.meta.url)),
    missionWorkspaceRoot, goalsRoot, runtimeDir, codexHome, statePath: path.join(runtimeDir, 'old-singleton-state.json'),
    lockPath: path.join(runtimeDir, 'runtime.lock'), pythonPath, codexCliPath: probe,
    modelCatalogPath: path.join(SOURCE_ROOT, PINNED_MODEL_CATALOG_RELATIVE_PATH),
    missionScriptPath: path.join(SOURCE_ROOT, 'scripts', 'tools', 'rh_mission.py'), missionModelProjectionPath: projectionPath,
    missionModelProjection: projection(object(ownerProjection.root_tool).model_projection),
    closeoutMissionModelProjection: projection(object(ownerProjection.closeout_root_tool).model_projection),
    researchReadRequestSchema: object(object(ownerProjection.research_read_tool).request_schema),
    candidateA1ReviewGrantInputSchema: object(object(ownerProjection.candidate_a1_review_tool).grant_input_schema),
    candidateA1ReviewRequestSchema: object(object(ownerProjection.candidate_a1_review_tool).request_schema),
    admissionCaseInputSchema: object(object(ownerProjection.admission_tool).case_input_schema),
    participantAdmissionCaseInputSchema: object(object(ownerProjection.admission_tool).participant_case_input_schema),
    admissionGrantInputSchema: object(object(ownerProjection.admission_tool).grant_input_schema),
    admissionRequestSchema: object(object(ownerProjection.admission_tool).request_schema),
    projectId, missionId, pollIntervalMs: 50, permissionProfileId: 'isolated-process-fixture', trustedMcpServerIds: [], trustedAppIds: [],
    expectedCliVersion: PINNED_CODEX_CLI_VERSION, expectedModelProvider: PINNED_MODEL_PROVIDER, expectedModel: PINNED_MODEL,
    reasoningEffort: PINNED_REASONING_EFFORT, observationLimits: { diskReserveBytes: 0, flushMilliseconds: 20 },
  }
  const native = new ControlledParticipants()
  native.observeBeforeRelease = !!previous
  const socketPath = path.join(runtimeDir, 'mission-control.sock'), proofPath = path.join(runtimeDir, 'participant-quiescence.json')
  const binding = { mission_id: missionId, release_sha: releaseSha, workspace_root: missionWorkspaceRoot }
  type Running = { done: boolean; error: unknown; result: Promise<void> }
  const running: Running[] = []
  const baselineSignals = process.listenerCount('SIGTERM')
  const start = (): Running => {
    const run: Running = { done: false, error: null, result: Promise.resolve() }
    const prior = running.length === 0 ? previous : undefined
    const selected = prior ? { ...config, repoRoot: prior.repoRoot, releaseSha: prior.releaseSha,
      serviceEntrypointPath: prior.serviceEntrypointPath,
      modelCatalogPath: path.join(prior.repoRoot, PINNED_MODEL_CATALOG_RELATIVE_PATH),
      missionScriptPath: path.join(prior.repoRoot, 'scripts', 'tools', 'rh_mission.py'),
      missionModelProjectionPath: path.join(prior.repoRoot, scientificProject(projectId).projectionName) } : config
    binding.release_sha = selected.releaseSha
    run.result = (prior?.run ?? runMissionHostProcess)({}, { config: selected, participantBoundaries: native }).then(() => { run.done = true }, error => {
      if (error instanceof (prior?.bridgeError ?? MissionBridgeError)) context.diagnostic(JSON.stringify({ fixtureOwnerErrors: error.ownerErrors,
        exitCode: error.exitCode, terminationSignal: error.terminationSignal }))
      run.done = true; run.error = error
    })
    running.push(run)
    return run
  }
  const request = async (operation: string, input: JsonObject = {}, operationId: string = randomUUID()): Promise<JsonObject> => new Promise((resolve, reject) => {
    const socket = net.createConnection(socketPath)
    let response = ''
    socket.setTimeout(10_000, () => { socket.destroy(); reject(new Error('Process control socket did not complete its bounded fixture request')) })
    socket.once('error', reject)
    socket.on('data', chunk => { response += chunk.toString('utf8') })
    socket.once('connect', () => socket.write(`${JSON.stringify({ operation_id: operationId, operation, binding, input })}\n`))
    socket.once('end', () => { try { resolve(object(JSON.parse(response))) } catch (error) { reject(error) } })
  })
  const status = async (): Promise<JsonObject> => {
    const envelope = await request('status')
    assert.equal(envelope.error, undefined, JSON.stringify(envelope))
    return object(envelope.result)
  }
  const awaitStatus = async (run: Running, condition: (value: JsonObject) => boolean): Promise<JsonObject> => {
    let last: JsonObject = {}
    try {
      await waitFor(async () => {
        try { last = await status(); return condition(last) }
        catch (error) { if (['ENOENT', 'ECONNREFUSED'].includes(String((error as NodeJS.ErrnoException).code))) return false; throw error }
      }, 'the actual process control status', () => run.error)
    } catch (error) {
      throw new Error(`Process control status did not satisfy the condition. Last actual status: ${JSON.stringify(last)}`, { cause: error })
    }
    return last
  }
  const signalStop = () => { assert.ok(process.listenerCount('SIGTERM') > baselineSignals); process.emit('SIGTERM') }
  const awaitPendingStop = (run: Running, stopId: string) => waitFor(async () => {
    const read = object((await request('operation', { operation_id: stopId })).result)
    assert.equal(read.status, 'found')
    const record = object(read.operation)
    assert.equal(object(record.request).operation_id, stopId)
    // The Host writes suspending before its stop effect returns to the control owner.
    if (record.state === 'prepared') return false
    assert.equal(record.state, 'pending')
    return true
  }, 'the original control operation to record its pending stop', () => run.error)
  const finish = async (run: Running) => { await waitFor(() => run.done, 'process collection', () => run.error); await run.result; if (run.error) throw run.error }
  cleanup = async () => {
    native.settle()
    native.closeBarrier?.resolve()
    await fs.promises.writeFile(release, 'release', { mode: 0o600 })
    for (const run of running) {
      if (!run.done && process.listenerCount('SIGTERM') > baselineSignals) process.emit('SIGTERM')
      await waitFor(() => run.done, 'fixture owner cleanup')
      await run.result
    }
    assert.equal(process.listenerCount('SIGTERM'), baselineSignals)
    await fs.promises.rm(root, { recursive: true, force: true })
  }
  return { root, config, native, socketPath, proofPath, entered, release, binding, start, request, status, awaitStatus, awaitPendingStop, signalStop, finish }
}

function executions(status: JsonObject): JsonObject[] {
  const participant = object(object(status.host).participants)
  assert.ok(Array.isArray(participant.executions))
  return participant.executions.map(object)
}

// Opt in on isolated staging. Use the same two fixture sources on each build.
// RH_PARTICIPANT_REPLAY=baseline (or candidate) node --test \
//   --test-name-pattern='provider-free participant performance' dist/participant-process.test.js
if (process.env.RH_PARTICIPANT_REPLAY) test('provider-free participant performance', async context => {
  const variant = process.env.RH_PARTICIPANT_REPLAY
  assert.ok(variant === 'baseline' || variant === 'candidate')
  assert.equal(process.platform, 'linux')
  const { replayPerformance } = await import('./participant-performance.js')
  const h = await fixture(context, false, undefined, true)
  let run = h.start()
  const live = await h.awaitStatus(run, status => executions(status).some(row => row.role === 'role1' && row.phase === 'running'))
  const role1 = executions(live).find(row => row.role === 'role1')!
  // A researcher can file a Candidate or Evidence. Creating Contexts
  // independently requires an investigation holder. The writer also shares
  // just the origin record with Role1 for the deliberate competing edits.
  const workers = ['p.replay-sender', 'p.replay-writer']
  for (const id of workers) {
    const assignment = await h.native.invokeTool(String(role1.executionId), 'rh_mission_organization', {
      operation: 'establish_investigation', input: {
        investigation_id: 'investigation.' + id, mandate: 'Exercise the isolated staging calculation fixtures.',
        maintenance_scopes: id === 'p.replay-writer'
          ? [{ owner_kind: 'context', owner_id: 'replay-origin', treatment_ids: null }] : [],
        participant_id: id, launch_id: 'launch.' + id, routine_succession: true,
      },
    })
    assert.equal(assignment.success, true, JSON.stringify(assignment.body))
  }
  const identities = [role1.participantId, ...workers]
  const current = async () => {
    const running = await h.awaitStatus(run, status => identities.every(id =>
      executions(status).some(row => row.participantId === id && row.phase === 'running')))
    return identities.map(id => executions(running).find(row => row.participantId === id)!)
  }
  const original = await current()
  const incarnation = (role1.observationIncarnations as string[])[0]!
  const stop = async () => { h.signalStop(); await h.finish(run) }
  await replayPerformance({
    context, variant, runtimeDir: h.config.runtimeDir, missionId: h.config.missionId, incarnation,
    participant: index => h.native.replayParticipant(String(original[index]!.executionId)),
    messages: h.native.replayInputs,
    restart: async () => {
      const hold = randomUUID()
      const paused = await h.request('pause', { reason: 'operator', detail: 'Replay restart check.' }, hold)
      assert.equal(object(paused.result).state, 'completed')
      await stop()
      run = h.start()
      const frozen = await h.awaitStatus(run, status => executions(status).some(row => row.phase === 'suspended'))
      assert.deepEqual((object(frozen.state).pauses as JsonObject[]).map(row => row.operation_id), [hold])
      const resumed = await h.request('resume', { pause_operation_ids: [hold] })
      assert.equal(object(resumed.result).state, 'completed')
      const keys = (rows: JsonObject[]) => rows.map(row => [row.participantId, row.executionId, row.nativeThreadId])
      assert.deepEqual(keys(await current()), keys(original))
    },
    awaitObservationDrain: () => waitFor(async () => (await readRhObservationRows(h.config.runtimeDir, incarnation, 0, 1))
      .manifest.clean_shutdown, 'the replay observation drain'),
  })
  await stop()
})

async function coreOrganization(config: MissionHostConfig): Promise<JsonObject[]> {
  const bridge = new PythonMissionBridge(config)
  try {
    const result = await bridge.readOrganization({ mode: 'list' })
    assert.equal(result.mission_id, config.missionId)
    assert.ok(Array.isArray(result.records))
    return result.records.map(object)
  } finally { await bridge.close() }
}

/** The persistent writer outlives the Python worker. Quiesce it through its
 * actual owner, using a fresh same-principal lease and the exact current cut. */
function startupWorkspaceMetadata(config: MissionHostConfig, quiesce = false): JsonObject {
  const source = [
    'import json,sys', 'from pathlib import Path', 'repo=Path(sys.argv[1])',
    "sys.path[:0]=[str(repo/'systems'/'mathematical_research'/'packages'/'research_core'),str(repo/'systems'/'workstation_control'/'packages')]",
    'from research_core.workspace_paths import WorkspacePaths,attest_current_principal',
    'from research_core.workspace_store import WorkspaceStore',
    'store=WorkspaceStore.open(WorkspacePaths.from_root(sys.argv[2]),expected_project_id=sys.argv[3])',
    'metadata=store.read_metadata()',
    'if sys.argv[4]=="quiesce" and metadata["current_writer_epoch"] is not None:',
    ' lease=store.reissue_writer_lease(attest_current_principal())',
    ' store.release_writer(lease,expected_project_commit=int(metadata["current_project_commit"]),expected_root_digest=str(metadata["current_root_digest"]),expected_canonical_authority_digest=str(metadata["canonical_authority_digest"]),lifecycle="quiesced")',
    ' metadata=store.read_metadata()',
    'print(json.dumps({key:metadata[key] for key in ("schema_version","root_digest_version","lifecycle","current_writer_epoch","current_project_commit","current_root_digest")}))',
  ].join('\n')
  const done = spawnSync(config.pythonPath, ['-X', 'utf8', '-c', source, SOURCE_ROOT,
    config.missionWorkspaceRoot, config.projectId, quiesce ? 'quiesce' : 'read'], {
    cwd: SOURCE_ROOT, encoding: 'utf8', windowsHide: true,
    env: { ...process.env, PYTHONUTF8: '1', PYTHONDONTWRITEBYTECODE: '1' },
  })
  assert.equal(done.status, 0, done.stderr)
  return object(JSON.parse(done.stdout))
}

test('quiesced schema13 startup admits the real Core before bootstrap and preserves Role1 on restart', processOptions, async context => {
  const h = await fixture(context)
  const quiesced = startupWorkspaceMetadata(h.config, true)
  assert.equal(quiesced.schema_version, 13)
  assert.equal(quiesced.root_digest_version, 6)
  assert.equal(quiesced.lifecycle, 'quiesced')
  assert.equal(quiesced.current_writer_epoch, null)
  let nativeCalls = 0
  const forbiddenNative: ParticipantBoundaryFactory = {
    create() { nativeCalls += 1; throw new Error('Initialization must not start native or provider execution') },
  }
  let firstRows: JsonObject[] | null = null
  let bootstrapId: string | null = null
  let pauses: unknown = null
  let previousWriter: unknown = null
  for (let incarnation = 0; incarnation < 2; incarnation += 1) {
    const lease = await acquireRuntimeLock(h.config.lockPath, h.config.releaseSha)
    const bridge = new PythonMissionBridge(h.config)
    let runtime: ParticipantRuntime | null = null
    try {
      // These are the real runtime, private CLI transport and persistent Core.
      // Do not run the participant loop or start the control socket: bootstrap
      // and restart need no native thread, account credential or model response.
      runtime = await createParticipantRuntime(h.config, bridge, forbiddenNative)
      const active = startupWorkspaceMetadata(h.config)
      assert.equal(active.lifecycle, 'active')
      assert.equal(typeof active.current_writer_epoch, 'number')
      if (incarnation > 0) assert.notEqual(active.current_writer_epoch, previousWriter)
      previousWriter = active.current_writer_epoch
      await runtime.host.initialize()
      assert.deepEqual(startupWorkspaceMetadata(h.config), active, 'same Host initialization does not reacquire or rewrite the writer')
      const snapshot = await bridge.hostSnapshot()
      assert.ok(snapshot.current_state)
      const organization = await bridge.readOrganization({ mode: 'list' })
      assert.equal(organization.mission_id, h.config.missionId)
      assert.ok(Array.isArray(organization.records))
      const rows = organization.records.map(object)
      const role1 = rows.filter(row => row.record_kind === 'responsibility' && row.record_id === `${h.config.missionId}.role1`)
      assert.equal(role1.length, 1)
      const state = await new ParticipantStateStore(path.join(h.config.runtimeDir, 'participants.json'), h.config.missionId).load()
      assert.deepEqual(state.executions, {})
      assert.equal(object(role1[0]!.document).current_holder_participant_id, `participant-${state.bootstrapOperationId}`)
      if (incarnation === 0) {
        firstRows = rows
        bootstrapId = state.bootstrapOperationId
        const pause = await runtime.control.execute({ operation_id: randomUUID(), operation: 'pause', binding: h.binding,
          input: { reason: 'maintenance', detail: 'Retain an explicit operational pause across writer admission and context renewal' } })
        assert.equal(pause.state, 'completed')
        pauses = (await runtime.control.snapshot()).pauses
        assert.equal((pauses as unknown[]).length, 1)
      } else {
        assert.equal(state.bootstrapOperationId, bootstrapId)
        assert.deepEqual(rows, firstRows, 'restart preserves the original Role1, launch and bootstrap organization')
        assert.deepEqual((await runtime.control.snapshot()).pauses, pauses, 'writer admission does not release an operational pause')
      }
      assert.equal(nativeCalls, 0)
    } finally {
      try { if (runtime) await runtime.close(); else await bridge.close() }
      finally { await lease.release() }
      const stopped = startupWorkspaceMetadata(h.config, true)
      assert.equal(stopped.lifecycle, 'quiesced')
      assert.equal(stopped.current_writer_epoch, null)
    }
  }
  assert.equal(nativeCalls, 0)
})

test('recovery acquisition serializes scientific writes and releases them before bulk finalization', processOptions, async context => {
  const record = path.join(SOURCE_ROOT, '.vector-mosaic-rh-mission-release.json')
  if (!fs.existsSync(record)) { context.skip('requires an installed Mission Host release'); return }
  const releaseSha = object(JSON.parse(await fs.promises.readFile(record, 'utf8'))).release_sha
  assert.match(String(releaseSha), /^[a-f0-9]{40}$/)
  const h = await fixture(context, false, String(releaseSha))
  const run = h.start()
  const live = await h.awaitStatus(run, value => executions(value).some(item => item.role === 'role1' && item.phase === 'running'))
  const role1 = executions(live).find(item => item.role === 'role1')!
  const pendingAcquisition = deferred(), allowAcquisition = deferred(), allowFinalizer = deferred()
  const preempted = deferred(), queued = deferred()
  const prepare = PythonMissionBridge.prototype.prepareRecoverySource
  let acquisitionFinished = false
  context.mock.method(PythonMissionBridge.prototype, 'prepareRecoverySource', async function (this: PythonMissionBridge,
    ...[request, signal, observer]: Parameters<typeof prepare>) {
    pendingAcquisition.resolve()
    await allowAcquisition.promise
    assert.ok(observer?.updatePreemption)
    observer.updatePreemption.addEventListener('abort', preempted.resolve, { once: true })
    const early = await prepare.call(this, request, signal, { ...observer,
      finalizer: terminal => { void allowFinalizer.promise.then(() => observer.finalizer?.(terminal)) } })
    assert.equal(early.status, 'acquired')
    acquisitionFinished = true
    return early
  })
  const requestId = randomUUID().replaceAll('-', '')
  const input = { protected_cut: null, protected_position: null }
  const source = h.request('prepare_recovery_source', input, requestId)
  try {
    await pendingAcquisition.promise
    const admit = ParticipantControl.prototype.admit
    context.mock.method(ParticipantControl.prototype, 'admit', function <T>(this: ParticipantControl, action: () => Promise<T>) {
      const result = admit.call(this, action)
      queued.resolve()
      return result
    })
    const semantic = PythonMissionBridge.prototype.executeParticipantSemanticOperation
    let originalWrites = 0
    context.mock.method(PythonMissionBridge.prototype, 'executeParticipantSemanticOperation', function (this: PythonMissionBridge,
      ...args: Parameters<typeof semantic>) {
      if (object(args[0]).operation === 'record_strategy') {
        originalWrites++
        assert.equal(acquisitionFinished, true, 'a scientific write reached Core before its recovery cut was acquired')
      }
      return semantic.apply(this, args)
    })
    const scientific = h.native.invokeTool(String(role1.executionId), 'rh_mission', { operation: 'record_strategy', input: {
      mission_continuation: 'continue', integrated_comparison: 'A scientific write during background recovery publication.',
      selected_bets: [], reconsideration_conditions: [{ condition: 'Revisit this synthetic Strategy after the source test.' }] } })
    await queued.promise
    allowAcquisition.resolve()
    const write = await scientific
    assert.equal(write.success, true, JSON.stringify(write.body))
    assert.equal(originalWrites, 1)
    const preemption = h.request('preempt_recovery_source_for_update', input, requestId)
    await preempted.promise
    allowFinalizer.resolve()
    const receipt = object((await source).result)
    assert.ok(['published', 'safe_skip'].includes(String(object(receipt.result).status)))
    assert.deepEqual(object((await preemption).result), receipt)
  } finally {
    allowAcquisition.resolve()
    allowFinalizer.resolve()
  }
  h.native.settle()
  h.signalStop()
  await h.finish(run)
})

test('operator socket delivers one attributed research request to the original running Role1', processOptions, async context => {
  const h = await fixture(context)
  const run = h.start()
  const live = await h.awaitStatus(run, value => executions(value).some(item => item.role === 'role1' && item.phase === 'running'))
  const role1 = executions(live).find(item => item.role === 'role1')!
  const id = randomUUID()
  const check = { request_operation_id: id }
  const absent = object((await h.request('read_role1_request', check)).result)
  assert.equal(absent.status, 'not_found')
  const input = { body: 'Examine the proposed sufficient criterion on its full domain.\nSource note: the bound depends on n.',
    references: [{ id: 'candidate:fixture-criterion', revision: 1 }] }
  const [first, replay] = await Promise.all([h.request('send_role1_request', input, id), h.request('send_role1_request', input, id)])
  assert.deepEqual(first, replay)
  const receipt = object(first.result)
  assert.equal(receipt.delivery_state, 'accepted')
  assert.equal(receipt.operation_id, id)
  assert.equal(receipt.responsibility_id, `${h.config.missionId}.role1`)
  assert.equal(receipt.mission_id, h.config.missionId)
  assert.equal(receipt.body, undefined)
  assert.deepEqual(await h.request('read_role1_request', check), first)
  const changed = await h.request('send_role1_request', { ...input, references: [] }, id)
  assert.equal(changed.error, 'participant_communication_operation_conflict')
  const forged = await h.request('send_role1_request', { ...input, target: { kind: 'participant', id: 'other' } })
  assert.equal(forged.error, 'participant_control_fields_invalid')
  assert.equal(h.native.operatorInputs.length, 1)
  const delivered = h.native.operatorInputs[0]!
  assert.equal(delivered.threadId, role1.nativeThreadId)
  const message = object(JSON.parse(delivered.text))
  assert.equal(message.message_id, receipt.message_id)
  assert.deepEqual(message.author, { owner: 'mission_operator', operation_id: id })
  assert.deepEqual(message.target, { kind: 'responsibility', id: receipt.responsibility_id })
  assert.equal(message.body, input.body)
  assert.deepEqual(message.references, input.references)
  const after = await h.status()
  assert.deepEqual(object(after.state).pauses, [])
  assert.equal(executions(after).find(item => item.role === 'role1')?.phase, 'running')
  assert.equal(h.native.activations.length, 1)
  h.signalStop()
  await h.finish(run)
})

test('actual process bootstrap and stop retain the socket and lease through command settlement and owner close', processOptions, async context => {
  const h = await fixture(context)
  h.native.commandAdmitted = true
  h.native.heldUnfinishedTurn = true
  h.native.closeBarrier = deferred()
  const run = h.start()
  const live = await h.awaitStatus(run, value => executions(value).some(item => item.role === 'role1' && item.phase === 'running'))
  const role1 = executions(live).find(item => item.role === 'role1')!
  assert.equal(executions(live).length, 1)
  assert.equal(h.native.activations.length, 1)
  assert.equal(object(live.state).pauses instanceof Array, true)
  const lease = JSON.parse(await fs.promises.readFile(h.config.lockPath, 'utf8')) as JsonObject
  assert.equal(lease.pid, process.pid)
  assert.equal(lease.releaseSha, h.config.releaseSha)
  assert.equal(typeof lease.token, 'string')
  await assert.rejects(acquireRuntimeLock(h.config.lockPath, h.config.releaseSha), /another RH Mission Host/)
  await missing(h.proofPath)
  h.signalStop()
  const waiting = await h.awaitStatus(run, value => executions(value).some(item => item.phase === 'suspending'))
  assert.equal(object(waiting.host).shutting_down, true)
  assert.deepEqual(object(waiting.state).pauses, [], 'SIGTERM uses the in-process shutdown barrier without writing a durable operator pause')
  assert.equal(run.done, false)
  assert.equal(h.native.closed.length, 0)
  await missing(h.proofPath)
  h.native.leaderExited = true
  await new Promise(resolve => setTimeout(resolve, 120))
  const stillWaiting = await h.status()
  assert.equal(executions(stillWaiting)[0]!.phase, 'suspending', 'leader exit does not establish settlement of its descendants')
  assert.equal(run.done, false)
  assert.equal(h.native.closed.length, 0)
  h.native.settle()
  await waitFor(() => h.native.closeStarted > 0, 'native owner close entry', () => run.error)
  assert.equal(run.done, false)
  assert.equal((await fs.promises.lstat(h.socketPath)).isSocket(), true)
  assert.equal(object(JSON.parse(await fs.promises.readFile(h.config.lockPath, 'utf8'))).token, lease.token)
  await missing(h.proofPath)
  const closing = await h.status()
  assert.equal(object(closing.host).closing, true)
  assert.deepEqual(object(closing.state).pauses, [])
  assert.equal(h.native.activations.length, 1)
  h.native.closeBarrier.resolve()
  await h.finish(run)
  await missing(h.socketPath)
  await missing(h.config.lockPath)
  const proof = object(JSON.parse(await fs.promises.readFile(h.proofPath, 'utf8')))
  assert.equal(proof.status, 'quiescent')
  assert.equal(proof.mission_id, h.config.missionId)
  assert.deepEqual(object(proof.control_state).pauses, [])
  assert.equal(h.native.closed.length, 1)
  const closedState = await new ParticipantStateStore(path.join(h.config.runtimeDir, 'participants.json'), h.config.missionId).load()
  const closedCustody = closedState.executions[String(role1.executionId)]!.closedNativeCustodies[String(role1.nativeCustodyId)]!
  assert.equal(closedCustody.finalCommandSequence, 1, 'retain the actual native registration counter at successful close')
  assert.equal(closedCustody.commands[0]!.descendantStatus, 'settled')
  assert.deepEqual(closedCustody.commands.find(command => command.itemId === 'declined-command'), {
    itemId: 'declined-command', turnId: 'held-unfinished-turn', processId: null,
    status: 'declined', exitCode: null, descendantStatus: 'unestablished',
  }, 'a declined command with no process is retained without inventing descendant settlement')
  const stoppedNative = object(object(closedState.executions[String(role1.executionId)]!.lastNativeState).participant)
  assert.equal(stoppedNative.activeTurnId, 'held-unfinished-turn', 'a drained admission-held turn is retained as unfinished')
  assert.equal(stoppedNative.goalStatus, 'paused', 'safe owner closure must not invent a completed scientific turn')
  const rows = await coreOrganization(h.config)
  const responsibility = rows.find(row => row.record_kind === 'responsibility' && row.record_id === `${h.config.missionId}.role1`)!
  assert.equal(object(responsibility.document).current_holder_participant_id, role1.participantId)
  assert.equal(object(responsibility.document).lifecycle, 'active')
  const participant = rows.find(row => row.record_id === role1.participantId)!
  assert.equal(object(participant.document).execution_state, 'suspended')
  const incarnations = role1.observationIncarnations as string[]
  assert.equal(incarnations.length, 1)
  let observed!: Awaited<ReturnType<typeof readRhObservationRows>>
  // Main intentionally bounds diagnostic drain independently of scientific
  // containment. Examine its actual final receipt without imposing a new
  // requirement that slow diagnostic I/O retain the Mission execution lease.
  await waitFor(async () => {
    observed = await readRhObservationRows(h.config.runtimeDir, incarnations[0]!, 0, 100)
    return observed.manifest.clean_shutdown
  }, 'the observation writer final receipt')
  const message = observed.observations.find(row => row.identity.thread_id === role1.nativeThreadId && row.content.length > 0)
  assert.ok(message)
  const contents = await Promise.all(message.content.map(handle => readRhObservationContent(h.config.runtimeDir, handle)))
  assert.match(contents.map(content => content.text).join(''), /Controlled initial participant/)
})

test('a complete Goal with an uncollected Code Mode result cannot become completed or quiescent', processOptions, async context => {
  const h = await fixture(context)
  const run = h.start()
  const live = await h.awaitStatus(run, value => executions(value).some(item => item.phase === 'running'))
  const executionId = String(executions(live)[0]!.executionId)
  const before = h.native.nativeStateReads
  h.native.goalComplete = true
  h.native.uncollectedCell = true
  h.native.notifyChanged(executionId)
  await waitFor(() => h.native.nativeStateReads > before, 'the actual Host terminal-state examination', () => run.error)
  assert.equal(executions(await h.status())[0]!.phase, 'running')
  h.signalStop()
  const waiting = await h.awaitStatus(run, value => executions(value).some(item => item.phase === 'suspending'))
  assert.equal(object(waiting.host).shutting_down, true)
  assert.deepEqual(object(waiting.state).pauses, [])
  await waitFor(() => h.native.cellPolls.length > 0, 'the shutdown pause to poll the uncollected cell', () => run.error)
  assert.equal(h.native.closed.length, 0)
  assert.equal(run.done, false)
  await missing(h.proofPath)
  h.native.settle()
  await h.finish(run)
  const cellProof = object(JSON.parse(await fs.promises.readFile(h.proofPath, 'utf8')))
  assert.equal(cellProof.status, 'quiescent')
  assert.deepEqual(object(cellProof.control_state).pauses, [])
  assert.equal(h.native.closed.length, 1)
  assert.equal(h.native.cellPolls.length, 1)
  assert.deepEqual(h.native.cellAcknowledgments, h.native.cellPolls)
})

test('actual calculation dispatcher accepts the prepared zero revision and rejects negative delivery revisions', processOptions, async context => {
  const h = await fixture(context)
  const dispatched: Array<{ action: string; executionId: string; deliveryId: string; revision: number }> = []
  // Isolate the calculation owner seam: this case exercises the real Host and
  // Runtime dispatch, not the separately qualified bulk-copy implementation.
  const prepare: ParticipantCalculations['prepareDelivery'] = async (_operationId, caller, sourceExecutionId, calculationId) => {
    assert.equal(sourceExecutionId, caller.executionId)
    return { deliveryId: `fixture-${calculationId}`, recipient: caller, revision: 0, state: 'prepared' }
  }
  const advance: ParticipantCalculations['advanceDelivery'] = async (_operationId, caller, deliveryId, revision) => {
    dispatched.push({ action: 'delivery_advance', executionId: caller.executionId, deliveryId, revision })
    return { deliveryId, revision: revision + 1, state: 'completed' }
  }
  const runDelivery: ParticipantCalculations['runDelivery'] = async (_operationId, caller, deliveryId, revision, shouldPause) => {
    assert.equal(await shouldPause(), false, 'the current running execution permits this delivery')
    dispatched.push({ action: 'delivery_run', executionId: caller.executionId, deliveryId, revision })
    return { deliveryId, revision: revision + 1, state: 'completed', runState: 'completed' }
  }
  context.mock.method(ParticipantCalculations.prototype, 'prepareDelivery', prepare)
  context.mock.method(ParticipantCalculations.prototype, 'advanceDelivery', advance)
  context.mock.method(ParticipantCalculations.prototype, 'runDelivery', runDelivery)
  const running = h.start()
  const live = await h.awaitStatus(running, value => executions(value).some(item => item.phase === 'running'))
  const executionId = String(executions(live)[0]!.executionId)
  const tool = h.native.records.get(executionId)!.request.dynamicTools!.find(item => item.name === 'rh_mission_calculation')
  assert.ok(tool)
  assert.equal(object(object(object(tool.inputSchema).properties).expected_revision).minimum, 0)
  for (const action of ['delivery_advance', 'delivery_run']) {
    const prepared = await h.native.invokeTool(executionId, 'rh_mission_calculation', { action: 'delivery_prepare', source_execution_id: executionId,
      calculation_id: action })
    assert.equal(prepared.success, true, JSON.stringify(prepared.body))
    const delivery = object(prepared.body.delivery)
    assert.equal(delivery.revision, 0)
    const accepted = await h.native.invokeTool(executionId, 'rh_mission_calculation', { action, delivery_id: delivery.deliveryId, expected_revision: delivery.revision })
    assert.equal(accepted.success, true, JSON.stringify(accepted.body))
    assert.equal(object(accepted.body.delivery).state, 'completed')
    assert.deepEqual(dispatched.at(-1), { action, executionId, deliveryId: delivery.deliveryId, revision: 0 })
    const before = dispatched.length
    const rejected = await h.native.invokeTool(executionId, 'rh_mission_calculation', { action, delivery_id: delivery.deliveryId, expected_revision: -1 })
    assert.equal(rejected.success, false)
    assert.equal(rejected.body.status, 'not_confirmed')
    assert.deepEqual(rejected.body.error, { error_class: 'Error', outcome: 'unresolved' })
    assert.equal(dispatched.length, before, 'invalid revisions must not reach the calculation owner')
  }
  assert.equal(dispatched.length, 2)
  h.signalStop()
  await h.finish(running)
})

test('calculation registration explains a missing command token and recovers the exact rejected operation', processOptions, async context => {
  const h = await fixture(context)
  const running = h.start()
  const live = await h.awaitStatus(running, value => executions(value).some(item => item.phase === 'running'))
  const executionId = String(executions(live)[0]!.executionId)
  const workspace = String(executions(live)[0]!.workspaceRoot)
  const runToken = randomUUID()
  const privateCommand = 'echo private-command-marker'
  const source = { reference: 'fixture-program', identity: 'program-revision' }
  const plan = {
    calculationId: 'registration-observation', runToken, purpose: 'Exercise registration diagnostics.',
    command: privateCommand, cwd: workspace, source, parameters: {}, inputs: [],
    progress: { reference: 'count-complete', identity: 'progress-v1' }, stop: { action: 'interrupt' },
    qualification: { sourceIdentity: source.identity, evidence: [{ reference: 'fixture-demonstration', identity: 'demonstration-revision' }],
      stoppingMechanism: 'Save the last complete batch.', resumptionMechanism: 'Read the retained batch.',
      repeatedWorkBound: 'One batch.', compatibility: 'Same program revision.' },
    stateReceiptPath: path.join(workspace, 'fixture-receipt.json'),
    resume: { owner: 'current participant', instructions: 'Read the original receipt.', needed: [] },
  }
  const register = context.mock.method(ParticipantCalculations.prototype, 'register')
  const request = { action: 'register', plan }
  const callId = randomUUID()
  const originalId = createHash('sha256').update(`${executionId}\0${callId}`).digest('hex')
  const first = await h.native.invokeTool(executionId, 'rh_mission_calculation', request, callId)
  assert.equal(first.success, false)
  assert.equal(first.body.operation_id, originalId)
  assert.equal(first.body.status, 'rejected')
  assert.equal(first.body.registration_effect, 'none')
  assert.equal(first.body.stage, 'plan_validation')
  assert.equal(object(first.body.error).code, 'calculation_launch_token_required')
  assert.equal(JSON.stringify(first.body).includes(runToken), false)
  assert.equal(JSON.stringify(first.body).includes(privateCommand), false)
  const dispatches = register.mock.callCount()
  assert.deepEqual(await h.native.invokeTool(executionId, 'rh_mission_calculation', request, callId), first)
  const recovered = await h.native.invokeTool(executionId, 'rh_mission_organization',
    { operation: 'original_operation', input: { operation_id: originalId } })
  assert.equal(recovered.success, true)
  assert.equal(recovered.body.operation_id, originalId)
  assert.equal(recovered.body.original_success, false)
  assert.deepEqual(recovered.body.original_response, first.body)
  const custody = object(recovered.body.custody_reference)
  assert.equal(custody.reference, `participant-operation:${executionId}#${originalId}`)
  assert.match(String(custody.identity), /^sha256:[0-9a-f]{64}$/)
  assert.equal(register.mock.callCount(), dispatches, 'neither exact replay nor original-operation lookup may repeat registration')

  // Fail one actual authority read before the publication boundary. A new,
  // independently identified call reaches this branch with a valid command token.
  const originalRead = PythonMissionBridge.prototype.readOrganization
  let rejectedChecks = 0
  context.mock.method(PythonMissionBridge.prototype, 'readOrganization', function (this: PythonMissionBridge,
    ...args: Parameters<typeof originalRead>) {
    if (args[0].mode === 'authorize_execution_control' && args[0].action === 'interrupt') {
      rejectedChecks++
      throw new Error('private authority detail at /private/fixture/check')
    }
    return originalRead.apply(this, args)
  })
  const opaque = await h.native.invokeTool(executionId, 'rh_mission_calculation',
    { action: 'register', plan: { ...plan, command: `${privateCommand} ${runToken}` } })
  assert.equal(rejectedChecks, 1)
  assert.equal(opaque.success, false)
  assert.equal(opaque.body.status, 'rejected')
  assert.equal(opaque.body.registration_effect, 'none')
  assert.equal(object(opaque.body.error).code, 'calculation_registration_check_failed')
  assert.doesNotMatch(JSON.stringify(opaque.body), /private-command-marker|private authority detail|\/private\/fixture\/check/)
  assert.equal(JSON.stringify(opaque.body).includes(runToken), false)
  const listed = await h.native.invokeTool(executionId, 'rh_mission_calculation', { action: 'list', execution_id: executionId })
  assert.equal(listed.success, true)
  assert.deepEqual(listed.body.calculations, [])
  h.signalStop()
  await h.finish(running)
})

test('the Host routes new and retained tool schemas to one managed launch and keeps the native permit out of replay', processOptions, async context => {
  const h = await fixture(context, false, undefined, true)
  const running = h.start()
  const live = await h.awaitStatus(running, value => executions(value).some(item => item.phase === 'running'))
  const execution = executions(live)[0]!
  const executionId = String(execution.executionId)
  const runToken = randomUUID()
  const plan = { calculationId: 'native-launch', command: 'echo ' + runToken, cwd: execution.workspaceRoot, runToken }
  const directive = { command: plan.command, cwd: plan.cwd, calculation_id: plan.calculationId, run_token: runToken }
  const inputs: unknown[] = []
  context.mock.method(ParticipantCalculations.prototype, 'requestLaunch',
    async (_operationId: string, _caller: unknown, input: unknown) => {
      inputs.push(input)
      return inputs.length === 1
        ? { status: 'launch_requested', calculation_id: plan.calculationId, run_token: runToken, managed_calculation_launch: directive }
        : { status: 'existing_launch', calculation_id: plan.calculationId, run_token: runToken }
    })
  const callId = randomUUID()
  const launch = { action: 'launch', plan }
  const first = await h.native.invokeTool(executionId, 'rh_mission_calculation', launch, callId)
  assert.equal(first.success, true, JSON.stringify(first.body))
  assert.equal(first.body.status, 'launch_requested')
  assert.deepEqual(first.directive, directive)
  assert.equal(JSON.stringify(first.body).includes(plan.command), false)
  const replay = await h.native.invokeTool(executionId, 'rh_mission_calculation', launch, callId)
  assert.equal(replay.directive, undefined)
  assert.equal(JSON.stringify(replay.body).includes(plan.command), false)
  const id = createHash('sha256').update(`${executionId}\0${callId}`).digest('hex')
  const original = await h.native.invokeTool(executionId, 'rh_mission_organization', { operation: 'original_operation', input: { operation_id: id } })
  assert.equal(original.success, true)
  assert.doesNotMatch(JSON.stringify(original.body), /managed_calculation_launch/)
  assert.equal(JSON.stringify(original.body).includes(plan.command), false)
  const retained = await h.native.invokeTool(executionId, 'rh_mission_calculation', { action: 'register', plan: { ...plan, launch: true } })
  assert.equal(retained.success, true, JSON.stringify(retained.body))
  assert.equal(retained.body.status, 'existing_launch')
  assert.equal(retained.directive, undefined)
  assert.deepEqual(inputs, [plan, plan])
  h.signalStop()
  await h.finish(running)
})

const calculationHash = (data: string | Buffer) => 'sha256:' + createHash('sha256').update(data).digest('hex')

async function prepareFixturePackage(root: string) {
  await fs.promises.mkdir(root, { recursive: true, mode: 0o700 })
  const program = [
    'const fs = require("node:fs")',
    'const state = JSON.parse(process.env.RH_CALCULATION_STATE)',
    'const {calculationId, runToken, sourceIdentity, parameters, inputs} = state',
    'const result = String(6 * 7)',
    'const path = require("node:path").resolve("answer.txt")',
    'const identity = "sha256:" + require("node:crypto").createHash("sha256").update(result).digest("hex")',
    'const progress = {unit:"blocks", completed:2, total:2, elapsedSeconds:1}',
    'fs.writeFileSync(path, result)',
    'fs.writeFileSync(state.progress.reference, JSON.stringify({schemaVersion:state.progress.identity,',
    '  calculationId, runToken, sourceIdentity, ...progress}))',
    'fs.writeFileSync(state.stateReceiptPath, JSON.stringify({schemaVersion:"workstation_control.rh_calculation_state.v1",',
    '  calculationId, runToken, sourceIdentity, parameters, inputs, revision:1, disposition:"completed", exitCode:0, progress,',
    '  files:[{path,size:result.length,identity}], continuation:null, resumedFrom:null, resumedMaterials:null}))',
  ].join('\n')
  await fs.promises.writeFile(path.join(root, 'run.cjs'), program, { mode: 0o555 })
  const manifest = JSON.stringify({ schemaVersion: 'mathematical_research.calculation_package.v1', packageId: 'fixture',
    files: [{ path: 'run.cjs', identity: calculationHash(program) }],
    operations: [{ id: 'multiply', version: '1', backend: 'cpu', description: 'Multiply two integers.', entrypoint: 'run.cjs' }] })
  await fs.promises.writeFile(path.join(root, 'manifest.json'), manifest, { mode: 0o600 })
  return new CalculationDeployment({ root }, process.getuid!())
}

async function verifyInstalledCenter(plan: CalculationPlan, calculation: JsonObject, diagnostics: JsonObject) {
  const receipt = object(object(calculation.retainedTerminal).receipt)
  assert.deepEqual(receipt, JSON.parse(await fs.promises.readFile(plan.stateReceiptPath, 'utf8')))
  assert.equal(receipt.calculationId, plan.calculationId)
  assert.equal(receipt.runToken, plan.runToken)
  assert.equal(receipt.sourceIdentity, plan.source.identity)
  assert.deepEqual(receipt.parameters, plan.parameters)
  assert.deepEqual(receipt.inputs, [])
  assert.equal(receipt.disposition, 'completed')
  assert.equal(receipt.exitCode, 0)
  const progress = object(diagnostics.progress)
  const observed = object(receipt.progress)
  assert.equal(progress.state, 'reported')
  assert.equal(progress.initialCompleted, 0)
  assert.ok(Number(progress.ratePerSecond) > 0)
  assert.equal(progress.estimatedRemainingSecondsAtSample, 0)
  assert.equal(progress.completed, progress.total)
  for (const field of ['unit', 'completed', 'total', 'initialCompleted', 'elapsedSeconds']) {
    assert.equal(progress[field], observed[field])
  }
  // Reconstruct the managed runner's sorted JSON binding from the actual
  // invocation rather than relying on the receipt's own declaration.
  const pin = object(plan.parameters.calculationPackage)
  const expected = { materials: [], parameters: { calculationPackage: { identity: pin.identity, packageId: pin.packageId },
    operation: plan.parameters.operation, samples: plan.parameters.samples }, program: plan.source.identity }
  assert.equal(observed.calculationBinding, calculationHash(JSON.stringify(expected)))
  const digests = new Map<string, string>()
  let report: JsonObject | undefined
  assert.ok(Array.isArray(receipt.files))
  for (const row of receipt.files.map(object)) {
    const filename = String(row.path)
    const bytes = await fs.promises.readFile(filename)
    const name = path.basename(filename)
    assert.equal(bytes.length, row.size)
    const digest = calculationHash(bytes)
    assert.equal(row.identity, digest)
    assert.equal(digests.has(name), false)
    digests.set(name, digest)
    if (name === 'report.json') report = object(JSON.parse(bytes.toString('utf8')))
  }
  assert.ok(report)
  assert.equal(report.schema, 'center-comparison.v1')
  assert.equal(report.profile, 'jet')
  assert.equal(report.input_kind, 'level-90-sampled-jets')
  assert.equal(object(report.generation).rows, plan.parameters.samples)
  assert.equal(object(report.generation).resumed_blocks, 0)
  assert.equal(progress.completed, Number(object(report.generation).blocks) + 1)
  assert.equal(digests.get('binding.json'), 'sha256:' + report.binding_sha256)
  assert.ok(Array.isArray(report.cases) && report.cases.length === 1)
  const result = object(report.cases[0])
  assert.equal(result.rows, plan.parameters.samples)
  assert.ok(Array.isArray(result.trials) && result.trials.length > 0)
  assert.equal(digests.get('center.request'), 'sha256:' + result.input_sha256)
  assert.equal(digests.get('center.expected'), 'sha256:' + result.response_sha256)
  return { identity: digests.get('report.json'), response: digests.get('center.expected'), rows: result.rows }
}

/** Read the real Host publication through the separately shipped operational reader. */
async function calculationTimings(config: MissionHostConfig, execution: JsonObject) {
  const incarnation = (execution.observationIncarnations as string[]).at(-1)
  assert.ok(incarnation)
  await waitFor(async () => (await readRhObservationRows(config.runtimeDir, incarnation, 0, 1))
    .manifest.clean_shutdown, 'the calculation observation drain')
  const source = [
    'import json,sys',
    'sys.path.insert(0,sys.argv[1])',
    'from systems.workstation_control.packages.rh_observation.operational_performance import operation_timings_page',
    'params=dict(include_host=True,incarnation=sys.argv[4],category="other",limit=50)',
    'rows=[]',
    'while True:',
    ' page=operation_timings_page(sys.argv[2],sys.argv[3],params,cursor_key="fixture-calculation-timings")',
    ' rows.extend(r for r in page["items"] if r["method"]=="rh_mission/participant_operation_timing" and r["tool"]=="rh_mission_calculation")',
    ' if not page["has_more"]: break',
    ' params["cursor"]=page["next_cursor"]',
    'print(json.dumps(rows))',
  ].join('\n')
  const done = spawnSync(config.pythonPath, ['-I', '-B', '-c', source, SOURCE_ROOT, config.runtimeDir,
    config.missionId, incarnation], { cwd: SOURCE_ROOT, encoding: 'utf8' })
  assert.equal(done.status, 0, done.stderr)
  const rows = (JSON.parse(done.stdout) as unknown[]).map(object)
  return (id: string, action: string): ReturnType<ParticipantTimings['snapshot']> => {
    const hits = rows.filter(row => row.operation_id === id)
    assert.equal(hits.length, 1, 'one Host timing per original calculation call')
    const row = hits[0]!
    assert.equal(row.epoch_id, execution.executionId)
    assert.equal(row.thread_id, execution.nativeThreadId)
    assert.equal(row.action, action)
    assert.ok(Array.isArray(row.stages))
    return Object.fromEntries(row.stages.map(object).map(({ stage, calls, failed_calls, wall_inclusive_seconds }) => {
      assert.ok(typeof stage === 'string' && typeof calls === 'number' && typeof failed_calls === 'number'
        && typeof wall_inclusive_seconds === 'number' && Number.isFinite(wall_inclusive_seconds) && wall_inclusive_seconds >= 0)
      return [stage, { calls, failed_calls, wall_inclusive_seconds }] as const
    }))
  }
}

async function retainedCalculation(context: test.TestContext, installed: boolean) {
  const predecessor = installed ? process.env.VM_RH_TEST_PREVIOUS_RELEASE : undefined
  const previous = predecessor !== undefined ? await previousInstalledHost(predecessor) : undefined
  const h = await fixture(context, false, undefined, true, undefined, previous)
  let deployment = new CalculationDeployment({})
  const selection = previous ? undefined : context.mock.method(CalculationDeployment, 'selected', () => deployment)
  const first = h.start()
  const live = await h.awaitStatus(first, value => executions(value).some(item => item.phase === 'running'))
  const original = executions(live)[0]!
  const executionId = String(original.executionId)
  const call = (input: JsonObject, callId?: string) => h.native.invokeTool(executionId, 'rh_mission_calculation', input, callId)
  const before = await call({ action: 'usage' })
  assert.equal(before.success, true, JSON.stringify(before.body))
  const hold = randomUUID()
  const state = () => new ParticipantStateStore(path.join(h.config.runtimeDir, 'participants.json'), h.config.missionId).load()
  const originalRequest = h.native.records.get(executionId)!.request
  const guidance = /rh_mission_calculation.{1,45}"action":"usage".{1,75}installed/s
  if (previous) {
    assert.equal(h.binding.release_sha, previous.releaseSha)
    assert.ok(originalRequest.dynamicTools?.some(tool => tool.name === 'rh_mission_calculation'))
    assert.equal(originalRequest.instructionHierarchy?.authorityRoot, path.join(previous.repoRoot, 'docs/systems/mathematical_research/Instructions'))
    assert.equal(h.native.policies.length, 1)
    if (previous.calculationIdentity === null) {
      assert.equal(before.body.calculationTools, undefined)
      assert.doesNotMatch(h.native.policies[0]!.text, guidance)
    } else {
      const previousTools = object(before.body.calculationTools)
      assert.equal(previousTools.state, 'installed')
      assert.deepEqual(previousTools.calculationPackage,
        { packageId: 'rh-calculations', identity: previous.calculationIdentity })
      assert.match(h.native.policies[0]!.text, guidance)
    }
    const pause = await h.request('pause', { reason: 'operator', detail: 'Retain the calculation participant across release selection.' }, hold)
    assert.equal(pause.error, undefined)
    assert.equal(object(pause.result).state, 'completed')
  } else assert.equal(object(before.body.calculationTools).state, 'unconfigured')
  h.signalStop()
  await h.finish(first)
  const closed = previous ? await state() : undefined

  const root = path.join(installed ? SOURCE_ROOT : h.root, 'native', 'research-calculation')
  if (installed) {
    if (process.env.VM_RH_CALCULATION_ROOT !== undefined) assert.equal(process.env.VM_RH_CALCULATION_ROOT, root)
    selection?.mock.restore() // Let the restarted Host select and check its own deployment.
  } else deployment = await prepareFixturePackage(root)
  const second = h.start()
  if (previous) {
    const paused = await h.awaitStatus(second, value => executions(value).some(item => item.phase === 'suspended'))
    assert.equal(h.binding.release_sha, h.config.releaseSha)
    assert.deepEqual((object(paused.state).pauses as JsonObject[]).map(row => row.operation_id), [hold])
    assert.equal(executions(paused)[0]!.executionId, executionId)
    assert.equal(executions(paused)[0]!.nativeThreadId, original.nativeThreadId)
    assert.equal(h.native.activations.length, 1)
    const resume = await h.request('resume', { pause_operation_ids: [hold] })
    assert.equal(resume.error, undefined)
    assert.equal(object(resume.result).state, 'completed')
  }
  const resumed = await h.awaitStatus(second, value => executions(value).some(item => item.phase === 'running'))
  const execution = executions(resumed)[0]!
  assert.equal(execution.executionId, executionId)
  assert.equal(execution.nativeThreadId, original.nativeThreadId)
  assert.equal(h.native.activations.filter(item => item.kind === 'resume' && item.executionId === executionId).length, 1)
  if (previous) {
    assert.equal(execution.participantId, original.participantId)
    assert.equal(execution.workspaceRoot, original.workspaceRoot)
    assert.notEqual(execution.nativeCustodyId, original.nativeCustodyId)
    const current = h.native.records.get(executionId)!.request
    assert.equal(current.instructionHierarchy?.authorityRoot, path.join(SOURCE_ROOT, 'docs/systems/mathematical_research/Instructions'))
    assert.deepEqual(current.dynamicTools, originalRequest.dynamicTools)
    assert.equal(current.objective, originalRequest.objective)
    assert.equal(h.native.policies.length, 2)
    const policy = h.native.policies[1]!
    assert.equal(policy.threadId, original.nativeThreadId)
    assert.equal(policy.custodyId, execution.nativeCustodyId)
    assert.match(policy.text, guidance)
    assert.ok(policy.text.includes('calculationTools.calculationPackage'))
    assert.ok(policy.text.includes('plan.parameters.calculationPackage'))
    context.diagnostic(JSON.stringify({ previousHost: previous.releaseSha, currentHost: h.config.releaseSha,
      retainedExecution: executionId, unchangedToolInterface: true, heldPolicyUpdated: true }))
  }
  const usage = await call({ action: 'usage' })
  assert.equal(usage.success, true, JSON.stringify(usage.body))
  const tools = object(usage.body.calculationTools)
  assert.equal(tools.state, 'installed')
  const manifest = await fs.promises.readFile(path.join(root, 'manifest.json'))
  const pin = object(tools.calculationPackage)
  assert.deepEqual(pin, { packageId: installed ? 'rh-calculations' : 'fixture', identity: calculationHash(manifest) })
  if (!installed) assert.equal(object(object(usage.body.storage).physical).state, 'unconfigured')
  const operations = (tools.operations as unknown[]).map(object)
  if (installed && process.env.VM_RH_CALCULATION_ROOT === undefined) {
    assert.deepEqual(operations.map(item => item.id).sort(), ['assess', 'eight', 'level90'])
    assert.ok(operations.every(item => item.backend === 'cpu' && item.version === h.config.releaseSha))
  }
  const operation = operations.find(item => item.id === (installed ? 'level90' : 'multiply') && item.backend === 'cpu')
  assert.ok(operation)
  assert.equal(operation.entrypoint, path.join(root, installed ? 'calculate.py' : 'run.cjs'))
  if (installed) {
    const lookup = spawnSync('/usr/bin/python3', ['-IB', String(operation.entrypoint), 'usage'], {
      cwd: String(execution.workspaceRoot), encoding: 'utf8', env: { PATH: '/usr/bin:/bin' },
    })
    assert.equal(lookup.status, 0, lookup.stderr)
    const usage = object(JSON.parse(lookup.stdout))
    const guides = object(object(usage.managed).guides)
    const sdk = object(usage.engineering).nativeSdk
    assert.equal(guides.engineering, path.join(root, 'engineering', 'README.md'))
    assert.deepEqual(tools.engineering, { guide: guides.engineering, nativeSdk: sdk,
      ...(sdk ? { expressionCpu: path.join(root, 'engineering', 'expression_cpu.md') } : {}) })
    assert.equal(object(tools.engineering).expressionCpu, guides.expressionCpu)
    const assistance = path.join(root, 'engineering', 'assistance.md')
    assert.equal(guides.assistance, assistance)
    assert.match(await fs.promises.readFile(assistance, 'utf8'), /collaboration\.spawn_agent/)
  }
  const inline = installed ? 'exec /usr/bin/python3 -I -B ' + shellQuote(String(operation.entrypoint)) + ' managed'
    : 'exec ' + shellQuote(process.execPath) + ' ' + shellQuote(String(operation.entrypoint))
  const workspace = String(execution.workspaceRoot)
  const source = { reference: 'fixture-program', identity: calculationHash(inline) }
  const progress = object(object(object(usage.body.custody).read).progress)
  assert.equal(progress.identity, 'workstation_control.rh_calculation_progress.v1')
  const plan: CalculationPlan = {
    calculationId: 'retained-' + operation.id, runToken: randomUUID(), purpose: 'Exercise worker discovery and original receipts.',
    command: '', cwd: workspace, source, inputs: [], parameters: { calculationPackage: pin,
      ...(installed ? { operation: operation.id, samples: 16 } : {}) },
    progress: { reference: path.join(workspace, 'progress.json'), identity: String(progress.identity) },
    stop: { action: 'interrupt' }, stateReceiptPath: path.join(workspace, 'state.json'),
    qualification: { sourceIdentity: source.identity, evidence: [{ reference: 'fixture', identity: 'controlled' }],
      stoppingMechanism: 'Fixture', resumptionMechanism: 'Fixture', repeatedWorkBound: 'One product', compatibility: 'Same operands' },
    resume: { owner: 'current participant', instructions: 'Read the original receipt.', needed: [] },
  }
  plan.command = calculationInlineCommand(inline, plan)
  // Use the retained schema before consuming a launch ID. The reply is an
  // inspection and cannot be interpreted as a managed launch directive.
  const route = object(object(usage.body.custody).inline_source_route)
  const preview = object(object(route.trial).command)
  assert.match(String(preview.result), /SIGTERM.*without waiting for another signal/)
  assert.match(String(preview.result), /checkpoint alone cannot demonstrate a director interrupt/)
  const metadata = { calculationId: plan.calculationId, runToken: plan.runToken, sourceIdentity: source.identity,
    inputs: plan.inputs, parameters: plan.parameters, progress: plan.progress, stateReceiptPath: plan.stateReceiptPath,
    resumeFrom: null, resumeMaterials: null }
  assert.deepEqual((preview.metadata_fields as string[]).slice().sort(), Object.keys(metadata).sort())
  const trial = { action: 'usage', plan: { trialCommand: { program: inline, metadata } } }
  const trialCall = randomUUID()
  const formatted = await h.native.invokeTool(executionId, 'rh_mission_calculation', trial, trialCall)
  assert.equal(formatted.success, true, JSON.stringify(formatted.body))
  assert.equal(formatted.body.source_command, plan.command)
  assert.equal(formatted.directive, undefined)
  assert.deepEqual(await h.native.invokeTool(executionId, 'rh_mission_calculation', trial, trialCall), formatted)
  for (const invalid of [{ ...trial.plan, launch: true },
    { trialCommand: { program: inline + '\n', metadata } },
    { trialCommand: { program: inline, metadata: { ...metadata, runToken: 'short' } } }]) {
    const refused = await call({ action: 'usage', plan: invalid })
    assert.equal(refused.success, false)
    assert.equal(object(refused.body.error).code, 'calculation_trial_invalid')
    assert.equal(refused.directive, undefined)
    assert.ok(!JSON.stringify(refused.body).includes(inline))
  }
  await missing(plan.stateReceiptPath)
  await missing(plan.progress.reference)
  // Actual qualification witnesses have their own interrupted/resumed inline test.
  // Supply that owner here and exercise real registration, publication and readback.
  const requestLaunch = ParticipantCalculations.prototype.requestLaunch
  context.mock.method(ParticipantCalculations.prototype, 'requestLaunch', async function (this: ParticipantCalculations,
    ...args: Parameters<typeof requestLaunch>) {
    this.options.owners.readPlanSupport = async (_caller, proposed) => ({
      state: 'supported', planDigest: calculationPlanDigest(proposed), evidence: { owner: 'controlled fixture' },
    })
    return requestLaunch.apply(this, args)
  })
  const request = { action: 'register', plan: { ...plan, launch: true } }
  h.native.calculationCommand = plan.command
  if (installed) {
    const oldIdentity = previous?.calculationIdentity ?? calculationHash('superseded calculation kit')
    assert.notEqual(pin.identity, oldIdentity)
    const stale = { ...plan, parameters: { ...plan.parameters,
      calculationPackage: { ...pin, identity: oldIdentity } } }
    stale.command = calculationInlineCommand(inline, stale)
    const previewStale = await call({ action: 'usage', plan: { trialCommand: { program: inline,
      metadata: { ...metadata, parameters: stale.parameters } } } })
    assert.equal(previewStale.success, false)
    assert.equal(object(previewStale.body.error).code, 'calculation_package_changed')
    assert.equal(previewStale.directive, undefined)
    const refused = await call({ action: 'register', plan: { ...stale, launch: true } })
    assert.equal(refused.success, false)
    assert.equal(object(refused.body.error).code, 'calculation_package_changed')
    assert.equal(refused.body.registration_effect, 'none')
    assert.equal(refused.directive, undefined)
  }
  const launchId = randomUUID(), readId = randomUUID(), repeatId = randomUUID()
  const launch = await call(request, launchId)
  assert.equal(launch.success, true, JSON.stringify(launch.body))
  assert.equal(launch.body.status, 'launch_requested')
  assert.ok(launch.directive)
  assert.equal(launch.directive.command, plan.command)
  assert.equal(launch.directive.cwd, workspace)
  const done = spawnSync('/bin/sh', ['-c', launch.directive.command], {
    cwd: launch.directive.cwd, encoding: 'utf8', env: { PATH: '/usr/bin:/bin' },
  })
  assert.equal(done.status, 0, done.stderr)
  h.native.commandAdmitted = true
  h.native.settle()
  const read = await call({ action: 'read', execution_id: executionId, calculation_id: plan.calculationId }, readId)
  assert.equal(read.success, true, JSON.stringify(read.body))
  const diagnostics = object(read.body.diagnostics)
  assert.equal(object(diagnostics.execution).result, 'completed')
  const calculation = object(read.body.calculation)
  assert.deepEqual(object(calculation.plan).parameters, plan.parameters)
  if (installed) {
    const report = await verifyInstalledCenter(plan, calculation, diagnostics)
    context.diagnostic(JSON.stringify({ operation: operation.id, package: pin.identity, report, progress: diagnostics.progress }))
  } else {
    assert.equal(object(diagnostics.progress).ratePerSecond, 2)
    assert.equal(await fs.promises.readFile(path.join(workspace, 'answer.txt'), 'utf8'), '42')
  }
  const repeated = await call(request, repeatId)
  assert.equal(repeated.success, true, JSON.stringify(repeated.body))
  assert.equal(repeated.body.status, 'existing_launch')
  assert.equal(repeated.directive, undefined)
  assert.equal(repeated.body.registration_operation_id, launch.body.registration_operation_id)
  assert.deepEqual(repeated.body.target, calculation.target)
  h.signalStop()
  await h.finish(second)
  if (!installed) {
    const measurement = await calculationTimings(h.config, execution)
    const launchStages = measurement(launchId, 'register')
    for (const stage of ['calculation', 'calculation_hold', 'calculation_hold_queue', 'calculation_support',
      'calculation_launch_request', 'calculation_publication', 'calculation_publication_queue'] as const) {
      assert.equal(launchStages[stage]?.calls, 1, stage)
      assert.equal(launchStages[stage]?.failed_calls, 0, stage)
    }
    assert.equal(launchStages.writer_admission?.calls, 2)
    assert.equal(launchStages.writer_queue?.calls, 2)
    assert.equal(launchStages.writer_queue?.wall_inclusive_seconds, launchStages.calculation_hold_queue!.wall_inclusive_seconds
      + launchStages.calculation_publication_queue!.wall_inclusive_seconds)
    const recovered = measurement(repeatId, 'register')
    assert.equal(recovered.calculation_hold_queue?.calls, 1)
    assert.equal(recovered.calculation_publication_queue, undefined)
    assert.equal(recovered.writer_queue?.calls, 1)
    assert.equal(measurement(readId, 'read').writer_queue, undefined)
    assert.equal(measurement(trialCall, 'usage').calculation?.calls, 1, 'replaying a trial adds no timing')
  }
  if (closed) {
    const latest = await state()
    assert.equal(latest.bootstrapOperationId, closed.bootstrapOperationId)
    assert.equal(latest.queryCursorKey, closed.queryCursorKey)
    assert.deepEqual(latest.executions[executionId]!.request, closed.executions[executionId]!.request,
      'Applying the selected release policy must leave the original request intact')
  }
}

test('retained BSD thread discovers a calculation package, launches via register and reads the original result',
  processOptions, context => retainedCalculation(context, false))
test('retained BSD thread runs the installed staging level90 package after restart without a second launch',
  { ...processOptions, skip: processOptions.skip || process.env.VM_RH_TEST_INSTALLED_CALCULATION !== '1' },
  context => retainedCalculation(context, true))

const nativeResearchOptions = { ...processOptions, skip: !process.env.RH_MANAGED_NATIVE_CODEX || 'linux' !== process.platform }

/** A private loopback provider scripts the decisions. The Host, Core, native
 * actors, commands, material custody and dynamic tool calls are real. */
async function nativeResearchSession(context: test.TestContext, workspaceCommands = false) {
  // Write only fixture steps. Node buffers TestContext diagnostics until the
  // test is over, which loses the failing step if teardown itself stalls.
  const progress = (step: string, data: JsonObject = {}) =>
    process.stdout.write(JSON.stringify({ native_research: step, ...data }) + '\n')
  const native = process.env.RH_MANAGED_NATIVE_CODEX!
  const parent = process.env.RH_MANAGED_NATIVE_FIXTURE_ROOT
  assert.ok(parent && path.isAbsolute(parent))
  assert.equal(await fs.promises.realpath(parent), parent)
  assert.equal(await fs.promises.realpath(native), native)
  for (const key of ['OPENAI_API_KEY', 'CODEX_API_KEY', 'OPENAI_ACCESS_TOKEN']) assert.equal(Boolean(process.env[key]), false)
  const h = await fixture(context, false, undefined, true, parent)
  const config = { ...h.config, codexCliPath: native }
  // A source test may select a separate installed runtime. The inner
  // sandbox re-execs that binary, so include just its runtime directory.
  const readOnlyRoots = [config.repoRoot]
  if (workspaceCommands && !native.startsWith(config.repoRoot + path.sep)) readOnlyRoots.push(path.dirname(native))
  const target = { kind: 'responsibility', id: config.missionId + '.role1' }
  type Request = { threadId: string; input: JsonObject[]; response: http.ServerResponse }
  const inbox: Request[] = []
  const pending = new Set<Request>()
  const finalItem = () => ({ type: 'message', id: randomUUID(), role: 'assistant',
    content: [{ type: 'output_text', text: 'Staging turn finished.' }] })
  const answer = (request: Request, item: JsonObject) => {
    assert.ok(pending.delete(request), 'native request already answered')
    const id = randomUUID()
    const events = [{ type: 'response.created', response: { id } }, { type: 'response.output_item.done', item },
      { type: 'response.completed', response: { id, usage: { input_tokens: 0, input_tokens_details: null,
        output_tokens: 0, output_tokens_details: null, total_tokens: 0 } } }]
    const payload = events.map(event => `event: ${event.type}\ndata: ${JSON.stringify(event)}\n\n`).join('')
    request.response.writeHead(200, { 'Content-Type': 'text/event-stream', 'Content-Length': Buffer.byteLength(payload) })
    request.response.end(payload)
  }
  let closing = false, failure: unknown
  const server = http.createServer((req, res) => {
    void (async () => {
      assert.equal(req.method, 'POST'); assert.equal(req.url, '/v1/responses'); assert.equal(req.headers.authorization, undefined)
      const chunks: Buffer[] = []
      for await (const chunk of req) chunks.push(Buffer.from(chunk))
      const wire = object(JSON.parse(Buffer.concat(chunks).toString('utf8')))
      const threadId = object(wire.client_metadata).thread_id
      assert.ok(typeof threadId === 'string' && Array.isArray(wire.input))
      const request = { threadId, input: wire.input.map(object), response: res }
      pending.add(request)
      res.once('close', () => {
        pending.delete(request)
        const position = inbox.indexOf(request)
        if (position >= 0) inbox.splice(position, 1)
      })
      if (closing) answer(request, finalItem())
      else inbox.push(request)
    })().catch(error => { failure = error; res.destroy() })
  })
  server.on('upgrade', (_req, socket) => {
    socket.on('error', () => socket.destroy())
    socket.end('HTTP/1.1 426 Upgrade Required\r\nContent-Length: 0\r\nConnection: close\r\n\r\n')
  })
  const check = (condition: () => boolean | Promise<boolean>, label: string) =>
    waitFor(condition, label, () => failure ?? context.signal.reason)
  const take = async (select: (request: Request) => boolean, label: string) => {
    await check(() => inbox.some(select), label)
    return inbox.splice(inbox.findIndex(select), 1)[0]!
  }
  const call = (request: Request, name: string, args: JsonObject, namespace?: string) => {
    const callId = randomUUID()
    progress(name, { operation: args.operation })
    answer(request, { type: 'function_call', call_id: callId, name, namespace, arguments: JSON.stringify(args) })
    return callId
  }
  const responses = new Map<string, { success: boolean; body: JsonObject }>()
  const result = async (callId: string) => {
    await check(() => responses.has(callId), 'the original native dynamic tool result ' + callId)
    const reply = responses.get(callId)!
    assert.ok(reply.success, JSON.stringify(reply.body))
    return reply.body
  }
  const bridge = new PythonMissionBridge(config)
  const read = bridge.readOrganization.bind(bridge)
  bridge.readOrganization = async (...args) => {
    try { return await read(...args) }
    catch (error) {
      if (args[0].mode === 'authorize_communication' && error instanceof MissionBridgeError) {
        context.diagnostic(JSON.stringify({ mode: args[0].mode, selector: args[0], owner_errors: error.ownerErrors }))
      }
      throw error
    }
  }
  const org = async (kind: 'responsibility' | 'participant', id: string) => {
    const result = await bridge.readOrganization({ mode: 'read', kind, id })
    assert.equal(result.mission_id, config.missionId)
    assert.ok(Array.isArray(result.records) && result.records.length === 1)
    const row = object(result.records[0])
    assert.equal(row.record_id, id)
    return object(row.document)
  }
  const priorHome = process.env.CODEX_HOME
  const stop = new AbortController()
  let runtime: ParticipantRuntime | undefined, running: Promise<unknown> | undefined
  const lock = await acquireRuntimeLock(config.lockPath, config.releaseSha)
  const close = async () => {
    progress('shutdown', { unanswered: pending.size })
    closing = true
    // Close admission synchronously, then let the original Host run finish
    // its own pause. No second pause request or durable operator hold.
    runtime?.beginShutdown()
    stop.abort()
    for (const request of pending) if (!request.response.destroyed) answer(request, finalItem())
    const pendingReport = setTimeout(async () => {
      const state = await runtime?.host.readStatus()
      const rows = (state?.executions ?? []) as JsonObject[]
      progress('shutdown_pending', { owners: rows.map(row => {
        const last = (row.lastNativeState ?? {}) as JsonObject
        const member = (last.participant ?? last) as unknown as ManagedParticipantState
        return { role: row.role, phase: row.phase, state: last.state,
          calculations: (last.calculations as JsonObject | undefined)?.status,
          outputs: (last.nativeOutputs as JsonObject | undefined)?.status,
          inferences: member.control?.familyActiveInference,
          tools: member.control?.familyAdmittedTools,
          commands: [member, ...(member.internalHelpers ?? [])].flatMap(actor =>
            actor.commands?.map(cmd => [cmd.status, cmd.exitCode, cmd.descendantStatus]) ?? []) }
      }) })
    }, 5000)
    try {
      await running
      progress('host_stopped')
      if (runtime) await runtime.close(); else await bridge.close()
      if (failure) throw failure
    } finally {
      clearTimeout(pendingReport)
      if (priorHome === undefined) delete process.env.CODEX_HOME; else process.env.CODEX_HOME = priorHome
      server.closeAllConnections()
      await new Promise<void>(resolve => server.close(() => resolve()))
      await lock.release()
      progress('closed')
    }
  }
  try {
    await new Promise<void>((resolve, reject) => { server.once('error', reject); server.listen(0, '127.0.0.1', resolve) })
    const address = server.address(); assert.ok(address && typeof address !== 'string')
    await fs.promises.writeFile(path.join(config.codexHome, 'config.toml'), [`model = "${config.expectedModel}"`,
      'model_provider = "openai"', 'cli_auth_credentials_store = "file"', 'project_root_markers = []',
      `openai_base_url = "http://127.0.0.1:${address.port}/v1"`, ''].join('\n'), { flag: 'wx', mode: 0o600 })
    process.env.CODEX_HOME = config.codexHome
    // As at real Host startup, prove the selected executable can enter its
    // sandbox under this unit before opening managed command custody.
    if (workspaceCommands) {
      await probeMissionSandbox(config)
      progress('sandbox_ready')
    }
    runtime = await createParticipantRuntime(config, bridge, { create(workspace, cb, exclusions) {
      return new CodexAppServerBoundary(native, workspace, {
        restartOnUnexpectedExit: false, managedDynamicToolExclusions: exclusions,
        goalPolicy: { permissionProfileId: config.permissionProfileId, expectedCliVersion: config.expectedCliVersion,
          expectedModelProvider: 'openai', expectedModel: config.expectedModel, reasoningEffort: config.reasoningEffort,
          modelCatalogPath: config.modelCatalogPath, appServerCwd: config.runtimeDir, protectedRoot: config.codexHome,
          readOnlyRoots, networkAccess: false }, trustedMcpServerIds: [], trustedAppIds: [],
        ...cb, dynamicToolHandler: async (nativeCall, binding) => {
          const output = await cb.onDynamicToolCall(nativeCall, binding)
          responses.set(nativeCall.callId, { success: output.success, body: object(JSON.parse(output.contentItems[0]!.text)) })
          return output
        },
      })
    } })
    running = runtime.host.run(stop.signal).catch(error => { failure = error })
    const first = await take(() => true, 'the native Role1 initial input')
    const holderId = (await org('responsibility', target.id)).current_holder_participant_id
    assert.equal(typeof holderId, 'string')
    const holder = await org('participant', String(holderId))
    assert.equal(holder.native_thread_id, first.threadId)
    return { runtime, first, holder, holderId, target, org, call, result, take, inbox, answer, finalItem, close, progress }
  } catch (error) {
    await close()
    throw error
  }
}

test('researcher sends to the current Role1 responsibility and Role1 reads the original held input', nativeResearchOptions, async context => {
  const { runtime, first, holder, holderId, target, org, call, result, take, inbox, answer, finalItem, close } =
    await nativeResearchSession(context)
  try {
    const operationId = randomUUID()
    const body = 'Staging correspondence ' + operationId + '. The coefficient is conditional on the stated hypothesis.'
    const workerId = 'p.mail-sender'
    const assigned = call(first, 'rh_mission_organization', { operation: 'assign_work', input: {
      assignment_id: 'assignment.mail', responsibility_id: target.id, parent_assignment_id: null, role: 'researcher',
      instructions: 'Send the exact staged coefficient to Role1.', participant_id: workerId, launch_id: 'launch.mail',
      routine_succession: true } })
    await result(assigned)
    const worker = await take(req => req.threadId !== first.threadId, 'the independently launched native researcher')
    const sender = await org('participant', workerId)
    assert.equal(sender.native_thread_id, worker.threadId)
    const recipient = runtime.host.boundaryForExecution(String(holder.execution_id))!
    assert.ok((await recipient.holdManagedParticipant(first.threadId)).held)
    for (const req of inbox.splice(0)) answer(req, finalItem())
    const sent = await result(call(worker, 'rh_mission_message', { operation: 'send', operation_id: operationId, target,
      body, references: [], attention: 'next_input' }))
    const message = object(sent.communication)
    assert.equal(message.body, body); assert.equal(message.operation_id, operationId)
    assert.deepEqual(message.target, target)
    assert.deepEqual(message.author, { participantId: workerId, executionId: sender.execution_id, nativeThreadId: worker.threadId })
    assert.ok(typeof message.message_id === 'string' && message.message_id.length > 0)
    assert.ok(Array.isArray(message.deliveries) && message.deliveries.length === 1)
    const delivery = object(message.deliveries[0]), prepared = object(delivery.native_prepared), outcome = object(delivery.outcome)
    assert.equal(object(delivery.target).participantId, holderId); assert.equal(object(delivery.target).executionId, holder.execution_id)
    assert.equal(object(delivery.target).nativeThreadId, first.threadId); assert.equal(outcome.state, 'accepted')
    assert.ok(typeof outcome.nativeInputId === 'string' && outcome.nativeInputId.length > 0)
    assert.equal(outcome.nativeInputId, prepared.nativeItemId)
    assert.equal((await recipient.readManagedParticipantState(first.threadId)).control?.held, true)
    await recipient.releaseManagedParticipant(first.threadId)
    // The recipient reads the ID found in its own serialized native input.
    // An accepted send or a Host-authored copy cannot satisfy this observation.
    let readCall: string | undefined
    while (!readCall) {
      const next = await take(req => req.threadId === first.threadId, 'Role1 native input after its hold')
      const originals = next.input.filter(row => row.type === 'message' && row.role === 'user' && Array.isArray(row.content))
        .flatMap(row => (row.content as JsonObject[]).filter(part => part.type === 'input_text' && part.text === delivery.presentation))
      if (!originals.length) { answer(next, finalItem()); continue }
      assert.equal(originals.length, 1)
      const original = object(JSON.parse(String(originals[0]!.text)))
      assert.equal(original.body, body); assert.equal(original.message_id, message.message_id)
      assert.deepEqual(original.author, message.author); assert.deepEqual(original.target, target)
      readCall = call(next, 'rh_mission_message', { operation: 'read', message_id: original.message_id })
    }
    const readback = object((await result(readCall)).communication)
    assert.deepEqual(readback, message)
    const replyRequest = await take(req => req.threadId === first.threadId && req.input.some(
      row => row.type === 'function_call_output' && row.call_id === readCall), 'native Role1 mailbox result')
    const output = replyRequest.input.find(row => row.type === 'function_call_output' && row.call_id === readCall)!.output
    const resultText = Array.isArray(output) ? object(output.find(part => object(part).type === 'input_text')).text : output
    assert.equal(typeof resultText, 'string')
    assert.deepEqual(object(JSON.parse(String(resultText))).communication, message)
    answer(replyRequest, finalItem())
    context.diagnostic(JSON.stringify({ sender: message.author, responsibility: target.id, holder: holderId,
      holder_execution: holder.execution_id, holder_thread: first.threadId, message_id: message.message_id, body,
      native_held_input_id: outcome.nativeInputId, delivery_id: delivery.delivery_id, native_input_and_mailbox_read: true }))
  } finally {
    await close()
  }
})

test('researcher obtains computational engineering help and another researcher reuses the checked return',
  nativeResearchOptions, async context => {
  const installed = path.join(SOURCE_ROOT, 'native/research-calculation')
  const kit = fs.existsSync(path.join(installed, 'manifest.json')) ? installed
    : path.join(SOURCE_ROOT, 'systems/mathematical_research/packages/research_calculations')
  const guide = await fs.promises.readFile(path.join(kit, 'engineering/assistance.md'), 'utf8')
  const blocks = (language: string) => Array.from(guide.matchAll(/^```(sh|json)\n([\s\S]*?)^```$/gm))
    .filter(match => match[1] === language).map(match => match[2]!)
  const [prepare, implement, verify] = blocks('sh')
  const [spawn, pack, unpack] = blocks('json').map(text => object(JSON.parse(text)))
  assert.ok(prepare && implement && verify && spawn && pack && unpack)
  const { first, target, org, call, result, take, answer, finalItem, close, progress } = await nativeResearchSession(context, true)
  const next = (request: typeof first, label: string) => take(row => row.threadId === request.threadId, label)
  const wireOutput = (request: typeof first, id: string) => {
    const reply = request.input.find(item => item.call_id === id
      && (item.type === 'custom_tool_call_output' || item.type === 'function_call_output'))
    assert.ok(reply, 'missing original tool response on native input')
    return Array.isArray(reply.output) ? reply.output.filter(part => part.type === 'input_text')
      .map(part => String(part.text)).join('\n') : String(reply.output)
  }
  const tool = async (request: typeof first, name: string, args: JsonObject) => {
    const id = call(request, name, args)
    const body = await result(id)
    const after = await next(request, name)
    assert.deepEqual(JSON.parse(wireOutput(after, id)), body)
    return { after, body }
  }
  const shell = async (request: typeof first, cmd: string) => {
    const id = randomUUID()
    progress('workspace_command')
    answer(request, { type: 'custom_tool_call', call_id: id, name: 'exec', namespace: 'functions',
      input: '// @exec: {"yield_time_ms":30000}\n'
        + 'let run = await tools.exec_command(' + JSON.stringify({ cmd, login: false, shell: '/bin/sh', yield_time_ms: 10000 })
        + '); let output = run.output; while (run.session_id) {'
        + 'run = await tools.write_stdin({session_id:run.session_id,chars:""}); output += run.output }'
        + 'text(JSON.stringify({status:run.exit_code,stdout:output}))' })
    const after = await next(request, 'workspace command')
    const line = wireOutput(after, id).split('\n').find(item => item.startsWith('{"status":'))
    assert.ok(line, 'the workspace command did not return a terminal result')
    const receipt = object(JSON.parse(line))
    const error = receipt.status === 0 ? undefined : String(receipt.stdout).slice(0, 1024)
    progress('workspace_return', { status: receipt.status, error })
    assert.equal(receipt.status, 0, error)
    return { after, stdout: String(receipt.stdout) }
  }
  const assign = async (request: typeof first, name: string, instructions: string) => {
    const id = 'p.' + name
    await result(call(request, 'rh_mission_organization', { operation: 'assign_work', input: {
      assignment_id: 'assignment.' + name, responsibility_id: target.id, parent_assignment_id: null,
      role: 'researcher', instructions, participant_id: id, launch_id: 'launch.' + name, routine_succession: true,
    } }))
    const worker = await take(row => row.threadId !== first.threadId, 'independently assigned ' + name)
    assert.equal((await org('participant', id)).native_thread_id, worker.threadId)
    return worker
  }
  try {
    const researcher = await assign(first, 'sieve', 'Size a point search by counting x passing the specified local square tests.')
    const peer = await assign(await next(first, 'second assignment'), 'reuse', 'Check the local sieve on a second interval.')
    const initial = await shell(researcher, prepare)
    assert.ok(initial.stdout.includes('four of the first five survive'))
    const reference = /^([a-f0-9]{64})  reference\.py$/m.exec(initial.stdout)?.[1]
    assert.ok(reference)
    call(initial.after, 'spawn_agent', spawn, 'collaboration')
    const roots = new Set([first.threadId, researcher.threadId, peer.threadId])
    const child = await take(row => !roots.has(row.threadId), 'direct computational helper')
    progress('helper_started')
    const assignment = child.input.find(item => item.type === 'agent_message' && item.author === '/root'
      && item.recipient === '/root/' + spawn.task_name)
    assert.ok(JSON.stringify(assignment)?.includes(String(spawn.message)), 'the exact assignment did not reach its helper')
    call(await next(researcher, 'parent after delegation'), 'wait_agent', { timeout_ms: 60000 }, 'collaboration')
    const built = await shell(child, implement)
    const report = object(JSON.parse(built.stdout))
    assert.equal(report.limit, 10_000_000_019)
    assert.equal(report.period, 107_113)
    assert.equal(report.per_period, 23 * 25 * 21)
    assert.equal(object(report.sha256)['reference.py'], reference)
    assert.ok(Number(object(report.seconds).combined) > 0 && Number(report.peak_KiB) > 0)
    const packed = await tool(built.after, 'rh_mission_message', pack)
    assert.equal(packed.body.status, 'packed')
    const handle = String(packed.body.capture_handle)
    assert.match(handle, /^capture:raw-capture:[a-f0-9]{48}$/)
    const files = (packed.body.files as unknown[]).map(object)
    assert.deepEqual(files.map(item => item.path), pack.paths)
    const sources = files.map((file, ordinal) => {
      const name = path.basename(String(file.path))
      assert.equal(file.artifact_handle, handle.replace('capture:', 'capture-artifact:') + '#' + ordinal)
      assert.equal(file.sha256, name === 'qualification.json' ? calculationHash(built.stdout).slice(7)
        : object(report.sha256)[name])
      return { captured_material_id: handle, artifact_ordinal: ordinal,
        exact_scope: 'Checked local sieve replay input ' + name, coverage: 'complete_artifact' }
    })
    const contribution = 'For x^3 - x, the masks and CRT count ' + report.count + ' hits below ' + report.limit
      + '. Each valid residue occurs once per period plus once in the tail if present. The direct square test agrees. '
      + handle + ' contains the Python source and costs. Replay python3 -B methods.py in sieve/. Local conditions only.'
    answer(packed.after, { ...finalItem(), content: [{ type: 'output_text', text: contribution }] })
    const returned = await next(researcher, 'helper return to its own researcher')
    progress('helper_finished')
    assert.ok(JSON.stringify(returned.input).includes(handle), 'missing Capture handle in the native helper return')
    const restore = async (request: typeof first, capture: string) => {
      const reply = await tool(request, 'rh_mission_message', { ...unpack, capture_handle: capture })
      assert.equal(reply.body.status, 'unpacked')
      assert.deepEqual(reply.body.files, files)
      return reply.after
    }
    const replay = await shell(await restore(returned, handle), verify)
    const [prior, observed] = replay.stdout.trimEnd().split('\n').slice(-2)
    assert.deepEqual(JSON.parse(prior!), report)
    const checked = object(JSON.parse(observed!))
    for (const field of ['limit', 'count', 'period', 'per_period', 'tail_length', 'tail_hits', 'sha256']) {
      assert.deepEqual(checked[field], report[field], field)
    }
    const evidenceId = 'evidence:local-square-sieve'
    const saved = await tool(replay.after, 'rh_mission', { operation: 'interpret_material', input: {
      evidence_id: evidenceId, capture_scopes: [...sources, { adopted_root_material: { channel: 'shell', content: replay.stdout },
        exact_scope: 'Replayed the restored reference, methods and qualification report.', coverage: 'complete_artifact' }],
      interpretation: 'calculation-memory. Replayed the implementation from helper ' + child.threadId + '. ' + contribution,
      scope: 'Integer x in [0,10000000019) with square x^3-x, including zero, modulo 43, 47 and 53.',
      strength: 'exact_finite_identity', limitations: ['These conditions alone do not establish a rational point.'],
      significance: 'The next search can use this cardinality without storing a byte for every candidate.',
    } })
    assert.equal(saved.body.status, 'completed')
    const record = (object(saved.body.result).records as unknown[]).map(object).find(row => row.record_id === evidenceId)
    assert.ok(record && Number.isSafeInteger(record.revision) && Number(record.revision) > 0)
    const references = [{ id: evidenceId, revision: record.revision }]
    const sent = await tool(saved.after, 'rh_mission_message', { operation: 'send', operation_id: randomUUID(),
      target: { kind: 'participant', id: 'p.reuse' }, body: contribution, references, attention: 'next_input' })
    const message = object(sent.body.communication)
    assert.equal(object(sent.body.delivery_receipt).state, 'accepted')
    // The peer's first request predates delivery. An active turn can be
    // steered or superseded. Read only from the request carrying the mail.
    if (!peer.response.destroyed) answer(peer, finalItem())
    const delivered = await next(peer, 'shared calculation in the peer’s own input')
    const presentation = object((message.deliveries as unknown[])[0]).presentation
    const original = delivered.input.filter(item => item.type === 'message' && item.role === 'user' && Array.isArray(item.content))
      .flatMap(item => (item.content as JsonObject[]).filter(part => part.type === 'input_text' && part.text === presentation))
    assert.equal(original.length, 1)
    const mail = object(JSON.parse(String(original[0]!.text)))
    assert.equal(mail.message_id, message.message_id)
    assert.deepEqual(mail.references, references)
    const received = await tool(delivered, 'rh_mission_message', { operation: 'read', message_id: mail.message_id })
    const shared = object(received.body.communication)
    assert.deepEqual(shared.references, references)
    const sharedHandle = /capture:raw-capture:[a-f0-9]{48}/.exec(String(shared.body))?.[0]
    assert.equal(sharedHandle, handle)
    const second = await shell(await restore(received.after, sharedHandle!), 'cd replay/sieve && python3 -B methods.py 107114')
    const changed = object(JSON.parse(second.stdout))
    assert.equal(changed.limit, 107114)
    assert.equal(changed.count, Number(report.per_period) + 1)
    assert.deepEqual(changed.sha256, report.sha256)
    context.diagnostic(JSON.stringify({ count: report.count, bound: report.limit, seconds: report.seconds,
      peak_KiB: report.peak_KiB, helper_return_replayed: true, evidence: references, second_count: changed.count,
      delivery: sent.body.delivery_receipt, scripted_decisions: true }))
  } catch (error) {
    progress('exercise_failed', { reason: error instanceof Error ? error.name : 'unknown',
      site: /participant-process\.test\.js:\d+:\d+/.exec(error instanceof Error ? error.stack ?? '' : '')?.[0] })
    throw error
  } finally {
    await close()
  }
})

test('researchers share selected workspace files through the retained message tool', processOptions, async context => {
  const h = await fixture(context, false, undefined, true)
  const first = h.start()
  const initial = await h.awaitStatus(first, value => executions(value).some(item => item.phase === 'running'))
  const role1 = executions(initial)[0]!
  for (const name of ['sender', 'recipient']) {
    const assign = await h.native.invokeTool(String(role1.executionId), 'rh_mission_organization', {
      operation: 'assign_work', input: {
        assignment_id: 'assignment.' + name, responsibility_id: h.config.missionId + '.role1', parent_assignment_id: null,
        role: 'researcher', instructions: 'Check the exact workspace files for this staged research assignment.',
        participant_id: 'p.' + name, launch_id: 'l.' + name, routine_succession: true,
      },
    })
    assert.equal(assign.success, true, JSON.stringify(assign.body))
  }
  const allAssigned = (value: JsonObject) => ['sender', 'recipient'].every(name =>
    executions(value).some(item => item.participantId === 'p.' + name && item.phase === 'running'))
  const assigned = executions(await h.awaitStatus(first, allAssigned))
  const sender = assigned.find(item => item.participantId === 'p.sender')!
  const recipient = assigned.find(item => item.participantId === 'p.recipient')!
  const source = String(sender.workspaceRoot), target = String(recipient.workspaceRoot)
  assert.notEqual(source, target)
  const files = new Map<string, Buffer>([
    ['proof.txt', Buffer.from('A∩B\r\n')],
    ['data/output.bin', Buffer.from([0, 255, 1, 128, 0])],
    ['data/empty', Buffer.alloc(0)],
  ])
  await fs.promises.mkdir(path.join(source, 'data'))
  for (const [rel, bytes] of files) await fs.promises.writeFile(path.join(source, rel), bytes)
  await fs.promises.writeFile(path.join(source, 'private-file'), 'outside selection')
  const message = 'rh_mission_message'
  const senderId = String(sender.executionId), receiverId = String(recipient.executionId)
  const messageSchema = (id: string) => h.native.records.get(id)!.request.dynamicTools?.find(tool => tool.name === message)?.inputSchema
  const checkGuide = async (id: string) => {
    const hierarchy = h.native.records.get(id)!.request.instructionHierarchy
    assert.ok(hierarchy)
    const guide = await fs.promises.readFile(path.join(hierarchy.authorityRoot, 'AGENTS.md'), 'utf8')
    assert.match(guide, /"operation":"pack_files"/)
    assert.match(guide, /"operation":"unpack_files"/)
  }
  assert.deepEqual(messageSchema(senderId), { type: 'object', additionalProperties: true })
  const retainedSchema = messageSchema(receiverId)
  assert.deepEqual(retainedSchema, messageSchema(senderId))
  const help = await h.native.invokeTool(senderId, message, { operation: 'usage' })
  assert.equal(help.success, true, JSON.stringify(help.body))
  assert.match(JSON.stringify(help.body), /pack_files/)
  assert.match(JSON.stringify(help.body), /unpack_files/)
  await checkGuide(senderId)
  const packed = await h.native.invokeTool(senderId, message, { operation: 'pack_files', paths: [...files.keys()] })
  assert.equal(packed.success, true, JSON.stringify(packed.body))
  const capture = packed.body.capture_handle
  assert.equal(typeof capture, 'string')
  assert.match(String(capture), /^capture:.+/)
  h.signalStop()
  await h.finish(first)
  const proof = object(JSON.parse(await fs.promises.readFile(h.proofPath, 'utf8')))
  assert.deepEqual(object(proof.control_state).pauses, [])
  const second = h.start()
  const resumed = executions(await h.awaitStatus(second, allAssigned)).find(item => item.participantId === 'p.recipient')!
  assert.equal(resumed.executionId, receiverId)
  assert.equal(resumed.nativeThreadId, recipient.nativeThreadId)
  assert.deepEqual(messageSchema(receiverId), retainedSchema)
  await checkGuide(receiverId)
  const unpacked = await h.native.invokeTool(receiverId, message, {
    operation: 'unpack_files', capture_handle: capture, destination: 'from-sender',
  })
  assert.equal(unpacked.success, true, JSON.stringify(unpacked.body))
  assert.equal(unpacked.body.status, 'unpacked', JSON.stringify(unpacked.body))
  for (const [rel, bytes] of files) assert.deepEqual(await fs.promises.readFile(path.join(target, 'from-sender', rel)), bytes)
  const native = process.env.RH_MANAGED_NATIVE_CODEX
  if (native) {
    const received = [...files.keys()].map(rel => path.join('from-sender', rel))
    const verify = spawnSync(native, ['sandbox', '--', '/usr/bin/sha256sum', '--', ...received], { cwd: target, encoding: 'utf8' })
    assert.equal(verify.status, 0, verify.stderr)
    assert.deepEqual(verify.stdout.trimEnd().split('\n'), [...files].map(([rel, bytes]) =>
      createHash('sha256').update(bytes).digest('hex') + '  ' + path.join('from-sender', rel)))
  }
  await missing(path.join(target, 'from-sender/private-file'))
  await missing(path.join(source, 'from-sender'))
  h.signalStop()
  await h.finish(second)
})

test('explicit pause survives actual process restart and only exact operator release resumes the original participant', processOptions, async context => {
  const h = await fixture(context)
  const first = h.start()
  const initial = await h.awaitStatus(first, value => executions(value).some(item => item.phase === 'running'))
  const original = executions(initial)[0]!
  const explicitPauseId = randomUUID()
  const pausedExplicit = await h.request('pause', { reason: 'operator', detail: 'Explicit operator hold before restart.' }, explicitPauseId)
  assert.equal(pausedExplicit.error, undefined)
  assert.equal(object(pausedExplicit.result).state, 'completed')
  h.signalStop()
  await h.finish(first)
  const proof = object(JSON.parse(await fs.promises.readFile(h.proofPath, 'utf8')))
  const pauses = object(proof.control_state).pauses as JsonObject[]
  assert.deepEqual(pauses.map(item => item.operation_id), [explicitPauseId], 'SIGTERM must not append a duplicate shutdown operator pause')
  const firstIndex = object(JSON.parse(await fs.promises.readFile(path.join(h.config.runtimeDir, 'participants.json'), 'utf8')))
  const second = h.start()
  const paused = await h.awaitStatus(second, value => executions(value).some(item => item.phase === 'suspended'))
  assert.deepEqual((object(paused.state).pauses as JsonObject[]).map(item => item.operation_id), [explicitPauseId])
  assert.equal(h.native.activations.length, 1)
  assert.equal(executions(paused)[0]!.executionId, original.executionId)
  assert.equal(executions(paused)[0]!.nativeThreadId, original.nativeThreadId)
  await missing(h.proofPath)
  const wrong = await h.request('resume', { pause_operation_ids: ['not-an-active-pause'] })
  assert.equal(wrong.error, 'participant_control_pause_not_active')
  assert.equal(h.native.activations.length, 1)
  const resumed = await h.request('resume', { pause_operation_ids: [explicitPauseId] })
  assert.equal(resumed.error, undefined)
  assert.equal(object(resumed.result).state, 'completed')
  const live = await h.awaitStatus(second, value => executions(value).some(item => item.phase === 'running'))
  assert.equal(executions(live)[0]!.executionId, original.executionId)
  assert.notEqual(executions(live)[0]!.nativeCustodyId, original.nativeCustodyId,
    'same continuing native thread does not imply the same physical Session after restart')
  const originalClosed = h.native.closedCustodies.get(String(original.nativeCustodyId))
  assert.equal(originalClosed?.executionId, original.executionId)
  assert.equal(originalClosed?.nativeThreadId, original.nativeThreadId)
  assert.equal(originalClosed?.finalCommandSequence, 0, 'this fixture Session actually registered no commands')
  assert.equal(h.native.activations.filter(item => item.kind === 'initial').length, 1)
  assert.equal(h.native.activations.filter(item => item.kind === 'resume').length, 1)
  h.signalStop()
  await h.finish(second)
  const nextIndex = object(JSON.parse(await fs.promises.readFile(path.join(h.config.runtimeDir, 'participants.json'), 'utf8')))
  assert.equal(nextIndex.queryCursorKey, firstIndex.queryCursorKey)
  assert.equal(nextIndex.bootstrapOperationId, firstIndex.bootstrapOperationId)
  const rows = await coreOrganization(h.config)
  assert.equal(rows.filter(row => row.record_kind === 'responsibility' && object(row.document).role === 'role1').length, 1)
})

test('clean SIGTERM and restart leaves zero pauses and resumes immediately without manual resume', processOptions, async context => {
  const h = await fixture(context)
  const first = h.start()
  const initial = await h.awaitStatus(first, value => executions(value).some(item => item.phase === 'running'))
  const original = executions(initial)[0]!
  assert.equal(h.native.activations.length, 1)
  h.signalStop()
  await h.finish(first)
  const proof = object(JSON.parse(await fs.promises.readFile(h.proofPath, 'utf8')))
  assert.equal(proof.status, 'quiescent')
  assert.deepEqual(object(proof.control_state).pauses, [])
  const second = h.start()
  const resumed = await h.awaitStatus(second, value => executions(value).some(item => item.phase === 'running'))
  assert.deepEqual(object(resumed.state).pauses, [])
  assert.equal(executions(resumed)[0]!.executionId, original.executionId)
  assert.equal(executions(resumed)[0]!.nativeThreadId, original.nativeThreadId)
  assert.equal(h.native.activations.filter(item => item.kind === 'resume').length, 1)
  h.signalStop()
  await h.finish(second)
})

test('a rejected control socket preserves the foreign file and closes initialized owners before releasing the lease', processOptions, async context => {
  const h = await fixture(context)
  const original = 'Unrelated private file; it is not a socket.'
  await fs.promises.writeFile(h.socketPath, original, { mode: 0o600 })
  const run = h.start()
  await waitFor(() => run.done, 'rejected socket process collection')
  assert.ok(run.error instanceof Error)
  assert.match(run.error.message, /existing_socket_invalid/)
  assert.equal(await fs.promises.readFile(h.socketPath, 'utf8'), original)
  assert.equal(h.native.activations.length, 0)
  await missing(h.proofPath)
  await missing(h.config.lockPath)
  const nextLease = await acquireRuntimeLock(h.config.lockPath, h.config.releaseSha)
  await nextLease.release()
  const rows = await coreOrganization(h.config)
  assert.equal(rows.filter(row => row.record_kind === 'responsibility' && object(row.document).role === 'role1').length, 1)
})

test('SIGTERM during real Core initialization prevents native activation and exits cleanly without persisting an operator hold', processOptions, async context => {
  const h = await fixture(context, true)
  const run = h.start()
  await waitFor(async () => {
    try { await fs.promises.lstat(h.entered); return true } catch (error) { if ((error as NodeJS.ErrnoException).code === 'ENOENT') return false; throw error }
  }, 'actual Python bridge worker initialization', () => run.error)
  h.signalStop()
  assert.equal(h.native.activations.length, 0)
  assert.equal(run.done, false)
  await missing(h.proofPath)
  await fs.promises.writeFile(h.release, 'release', { mode: 0o600 })
  await h.finish(run)
  assert.equal(h.native.activations.length, 0)
  await missing(h.socketPath)
  await missing(h.config.lockPath)
  const proof = object(JSON.parse(await fs.promises.readFile(h.proofPath, 'utf8')))
  assert.equal(proof.status, 'quiescent')
  assert.deepEqual(object(proof.control_state).pauses, [])
})

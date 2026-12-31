import { parseOperatorCommand, requestControl, summarizeControl } from './operate.js'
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
import { PINNED_MODEL, PINNED_MODEL_PROVIDER, PINNED_CODEX_CLI_VERSION, PINNED_MODEL_CATALOG_RELATIVE_PATH,
  acquireRuntimeLock, researchFamilyRuntime, type MissionHostConfig, type MissionModelProjection } from './config.js'
import { probeMissionSandbox, runMissionHostProcess } from './main.js'
import { BSD_PROJECT_ID, COLLATZ_PROJECT_ID, scientificProject } from './scientific-project.js'
import { MissionBridgeError, PythonMissionBridge, type JsonObject } from './mission-bridge.js'
import { fixtureBridgePython, initializeParticipantWorkspace, resolvePythonExecutable, shellQuote } from './participant-bridge.fixture.js'
import { ParticipantStateStore } from './participant-state.js'
import { CalculationDeployment } from './participant-calculation-deployment.js'
import { ParticipantCalculations, calculationInlineCommand, calculationPlanDigest, type CalculationPlan } from './participant-calculations.js'
import { createParticipantRuntime, type ParticipantRuntime } from './participant-runtime.js'
import { ParticipantControl } from './participant-control.js'
import { continuationGuidance, continuationPrompt } from './participant-continuation-guidance.js'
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
  readonly records = new Map<string, { request: ManagedParticipantRequest; threadId: string; custodyId: string; held: boolean
    historicalGoal: string | null; turnId: string | null; interrupted: boolean }>()
  readonly continuations: Array<{ executionId: string; predecessor: string | null; turnId: string }> = []
  readonly activations: Array<{ executionId: string; kind: 'initial' | 'resume' }> = []
  readonly recoveries: string[] = []
  readonly parked: string[] = []
  readonly operatorInputs: Array<{ threadId: string; deliveryId: string; text: string }> = []
  readonly replayInputs = new Map<string, string>()
  readonly policies: Array<{ threadId: string; custodyId: string; text: string }> = []
  observeBeforeRelease = false
  legacyOpening = false
  readonly closed: string[] = []
  readonly closedCustodies = new Map<string, ManagedParticipantClosedCustody>()
  closeStarted = 0
  closeBarrier: ReturnType<typeof deferred> | null = null
  commandAdmitted = false
  calculationCommand?: string
  leaderExited = false
  descendantsSettled = false
  turnComplete = false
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

  async invokeTool(executionId: string, tool: 'rh_mission' | 'rh_mission_calculation' | 'rh_mission_organization' | 'rh_mission_message' | 'rh_mission_research_read', input: JsonObject,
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
    const turnId = entry.held && this.heldUnfinishedTurn ? 'held-unfinished-turn' : entry.turnId
    const activeTurnId = this.turnComplete || entry.interrupted ? null : turnId
    return {
      executionId, threadId: entry.threadId, mode: entry.request.mode,
      goal: entry.historicalGoal === null ? null : { threadId: entry.threadId, objective: entry.historicalGoal,
        status: entry.request.mode === 'turn' || parked ? 'paused' : 'active', tokensUsed: 0, timeUsedSeconds: 0, createdAt: 1, updatedAt: 1 },
      threadStatus: activeTurnId ? 'active' : 'idle', activeTurnId, descendants: [], nativeMaterialObservations: [],
      freshness: 'fresh', observedAt: new Date().toISOString(), readErrors: [],
      lifecycle: parked ? unresolved || this.uncollectedCell ? 'parking' : 'suspended' : 'active', pendingOwnerOperations: 0, uncertainInputs: [],
      commandCoverage: 'connection_lifetime', latestTurn: turnId === null ? null :
        { id: turnId, status: this.turnComplete ? 'completed' : entry.interrupted ? 'interrupted' : 'inProgress' },
      commands,
      control: { executionId, custodyId: entry.custodyId, commandSequence: this.commandAdmitted ? 1 : 0,
        held: entry.held, managedContinuation: 'compare_and_start_v1', admittedTools: admittedToolCalls.length, activeInference: 0, admittedToolCalls,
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
      // Only a historical pre-Apeiros fixture may have a native Goal.
      // A release change alone says nothing about who continues the thread.
      const predecessor = this.legacyOpening && activation === 'initial'
      assert.equal(request.mode, predecessor ? 'goal' : 'turn')
      if (!predecessor) assert.equal(request.continuation?.owner, 'apeiros')
      if (!entry) {
        assert.equal(activation, 'initial', 'recovery cannot invent another native participant')
        const threadId = `01900000-0000-7000-8000-${String(++this.threadSequence).padStart(12, '0')}`
        entry = { request, threadId, custodyId, held: true, interrupted: false,
          historicalGoal: predecessor ? request.objective : null, turnId: null }
        this.records.set(executionId, entry)
      }
      if (expectedThread) assert.equal(entry.threadId, expectedThread)
      entry.custodyId = custodyId
      const identity = { executionId, threadId: entry.threadId, mode: request.mode }
      const refreshed = await callbacks.onManagedParticipantIdentityMaterialized({ ...identity, workspaceRoot, activation, custodyId, objective: request.objective,
        ...(activation === 'recover' ? { nativeGoalState: entry.historicalGoal === null ? 'absent' : 'present' } : {}) })
      entry.request = { ...request, ...(refreshed?.objective ? { objective: refreshed.objective } : {}),
        ...(refreshed?.initialContextText === undefined ? {} : { initialContextText: refreshed.initialContextText ?? undefined }) }
      if (activation === 'recover') this.recoveries.push(executionId)
      else {
        if (this.observeBeforeRelease) {
          assert.equal(entry.held, true)
          await callbacks.onManagedParticipantBeforeRelease({ ...identity, custodyId })
        }
        if (predecessor) entry.historicalGoal = entry.request.objective
        else if (activation === 'initial') entry.turnId = 'original-turn'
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
        const entry = this.records.get(actual.executionId)!
        entry.held = true
        if (actual.activeTurnId && !this.heldUnfinishedTurn) entry.interrupted = true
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
        const prior = options?.afterInterruptedTurn ?? options?.afterCompletedTurn
        if (prior) {
          assert.equal(actual.mode, 'turn')
          assert.equal(actual.activeTurnId, null)
          assert.equal(actual.latestTurn?.id ?? null, prior.turnId)
          assert.equal(actual.latestTurn?.status === 'interrupted', !!options?.afterInterruptedTurn)
          assert.equal(prior.custodyId, custodyId)
          const result = { deliveryId: input.deliveryId, nativeTurnId: null, nativeInputId: null, reason: null }
          if (!await prior.admit()) return { ...result, state: 'unavailable' }
          const entry = this.records.get(actual.executionId)!
          entry.turnId = randomUUID()
          entry.interrupted = false
          this.turnComplete = false
          this.continuations.push({ executionId: actual.executionId, predecessor: prior.turnId, turnId: entry.turnId })
          return { ...result, state: 'accepted', nativeTurnId: entry.turnId }
        }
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

function readerSelections(schema: JsonObject): JsonObject[] {
  assert.ok(Array.isArray(schema.oneOf))
  const retrieve = schema.oneOf.map(object).find(form => object(object(form.properties).mode).const === 'retrieve')
  const alternatives = object(object(object(retrieve).properties).selection).oneOf
  assert.ok(Array.isArray(alternatives))
  return alternatives
}

function selectionName(form: JsonObject) {
  return String(object(object(form.properties).mode).const)
}

function readerContract(source: JsonObject, current: boolean) {
  // Retained threads keep the original tool. Its accepted input shapes must
  // survive a guidance update. Compare the two copies of each changed guide
  // before separating its prose from the wire contract.
  const copy = structuredClone(source)
  const forms = readerSelections(object(object(copy.research_read_tool).request_schema))
  const usage = object(object(object(copy.root_tool).model_projection).usage)
  const guide = object(object(usage.operation_guides).retrieve)
  const operations = object(usage.index).operations
  const choices = object(guide.input_schema).oneOf
  assert.ok(Array.isArray(operations) && Array.isArray(choices))
  const summary = object(operations.map(object).find(row => row.operation === 'retrieve'))
  assert.equal(summary.purpose, guide.purpose)
  const prose = (field: JsonObject, key = 'description') => {
    const value = field[key]
    assert.ok(typeof value === 'string' && value.trim().length > 0)
    delete field[key]
  }
  prose(summary, 'purpose')
  prose(guide, 'purpose')
  // Only descriptions on the exact typed scientific source object can
  // change. Neither the allowed roles nor any commitment becomes optional.
  function sourceHelp(value: unknown): void {
    if (!value || typeof value !== 'object') return
    const node = value as JsonObject
    if (Object.hasOwn(node, 'roles') && Object.hasOwn(node, 'why') && Object.hasOwn(node, 'dependency')) {
      for (const key of ['roles', 'why', 'dependency']) {
        const field = object(node[key])
        if (current || field.description !== undefined) prose(field)
      }
    }
    for (const v of Object.values(node)) sourceHelp(v)
  }
  for (const op of ['record_context', 'synthesize', 'interpret_material']) {
    sourceHelp(object(object(usage.operation_guides)[op]).input_schema)
  }
  const delivery = (field: JsonObject) => {
    prose(field)
    if (current || (Array.isArray(field.enum) && field.enum.includes('progressive'))) {
      assert.deepEqual(field.enum, ['early', 'complete', 'progressive'])
      field.enum = ['early', 'complete']
    } else assert.deepEqual(field.enum, ['early', 'complete'])
  }
  const compare = forms.find(form => selectionName(form) === 'compare')
  if (compare && object(compare.properties).queries) {
    delivery(object(object(compare.properties).delivery))
    prose(object(object(compare.properties).queries))
  }
  for (const mode of ['discover', 'discover_batch']) {
    const reader = object(forms.find(form => selectionName(form) === mode))
    const help = object(choices.map(object).find(form => selectionName(form) === mode))
    assert.deepEqual(reader, help)
    for (const form of [reader, help]) {
      const fields = object(form.properties)
      delivery(object(fields.delivery))
      const query = mode === 'discover' ? fields : object(object(object(fields.queries).items).properties)
      if (mode === 'discover_batch') prose(object(fields.queries))
      prose(object(query.query))
      prose(object(query.matching))
    }
  }
  return copy
}

function assertRetainedReader(previous: JsonObject, current: JsonObject) {
  // Keep existing selections in the same order and allow only the two additive reads.
  const prior = readerContract(previous, false)
  const copy = readerContract(current, true)
  const old = readerSelections(object(object(prior.research_read_tool).request_schema)).map(selectionName)
  const modes = readerSelections(object(object(copy.research_read_tool).request_schema))
  for (const name of ['compare', 'contributions']) {
    const matches = modes.filter(form => selectionName(form) === name)
    assert.equal(matches.length, 1)
    if (!old.includes(name)) modes.splice(modes.indexOf(matches[0]!), 1)
  }
  assert.deepEqual(copy, prior)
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

async function fixture(context: test.TestContext, blockInitialization = false) {
  const root = await fs.promises.mkdtemp(path.join(os.tmpdir(), 'ap-'))
  let cleanup = async () => { await fs.promises.rm(root, { recursive: true, force: true }) }
  context.after(() => cleanup())
  const runtimeDir = path.join(root, 'runtime'), goalsRoot = path.join(root, 'goals'), codexHome = path.join(root, 'codex-home')
  for (const directory of [runtimeDir, goalsRoot, codexHome]) await fs.promises.mkdir(directory, { mode: 0o700 })
  const python = resolvePythonExecutable(SOURCE_ROOT)
  const releaseSha = 'a'.repeat(40)
  const missionWorkspaceRoot = path.join(root, 'mission')
  const projectId = BSD_PROJECT_ID
  const missionId = 'mission.bsd.autonomous.1'
  const projectionPath = path.join(root, 'model-projection.json')
  const selectedPath = projectionPath
  const ownerProjection = initializeParticipantWorkspace(python, missionWorkspaceRoot, projectId, missionId,
    releaseSha, projectionPath, SOURCE_ROOT, 'persistent')
  const probe = path.join(root, 'native-probe')
  await fs.promises.writeFile(probe, '#!/bin/sh\nexit 0\n', { mode: 0o700 })
  const entered = path.join(root, 'initialization-entered'), release = path.join(root, 'release-initialization')
  const pythonPath = await fixtureBridgePython(root, SOURCE_ROOT, python, blockInitialization ? { entered, release } : undefined)
  const config: MissionHostConfig = {
    repoRoot: SOURCE_ROOT, releaseSha, serviceEntrypointPath: fileURLToPath(new URL('./main.js', import.meta.url)),
    missionWorkspaceRoot, goalsRoot, runtimeDir, codexHome, statePath: path.join(runtimeDir, 'old-singleton-state.json'),
    lockPath: path.join(runtimeDir, 'runtime.lock'), pythonPath, codexCliPath: probe,
    modelCatalogPath: fileURLToPath(new URL('../test-fixtures/codex-model-catalog.0.177.4.json', import.meta.url)),
    missionScriptPath: path.join(SOURCE_ROOT, 'scripts', 'tools', 'rh_mission.py'), missionModelProjectionPath: selectedPath,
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
    reasoningEffort: 'persistent', helperReasoningEffort: 'persistent', observationLimits: { diskReserveBytes: 0, flushMilliseconds: 20 },
  }
  const native = new ControlledParticipants()
  const socketPath = path.join(runtimeDir, 'mission-control.sock'), proofPath = path.join(runtimeDir, 'participant-quiescence.json')
  const binding = { mission_id: missionId, release_sha: releaseSha, workspace_root: missionWorkspaceRoot }
  type Running = { done: boolean; error: unknown; result: Promise<void> }
  const running: Running[] = []
  const baselineSignals = process.listenerCount('SIGTERM')
  const start = (): Running => {
    const run: Running = { done: false, error: null, result: Promise.resolve() }
    run.result = runMissionHostProcess({}, { config, participantBoundaries: native }).then(() => { run.done = true }, error => {
      if (error instanceof MissionBridgeError) context.diagnostic(JSON.stringify({ fixtureOwnerErrors: error.ownerErrors,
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

async function coreOrganization(config: MissionHostConfig): Promise<JsonObject[]> {
  const bridge = new PythonMissionBridge(config)
  try {
    const result = await bridge.readOrganization({ mode: 'list' })
    assert.equal(result.mission_id, config.missionId)
    assert.ok(Array.isArray(result.records))
    return result.records.map(object)
  } finally { await bridge.close() }
}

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
  assert.equal(stoppedNative.goalStatus, null, 'an unfinished Apeiros turn must not acquire a Goal')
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

test('a completed research turn with an uncollected Code Mode result cannot close the participant or become quiescent', processOptions, async context => {
  const h = await fixture(context)
  const run = h.start()
  const live = await h.awaitStatus(run, value => executions(value).some(item => item.phase === 'running'))
  const executionId = String(executions(live)[0]!.executionId)
  const before = h.native.nativeStateReads
  h.native.turnComplete = true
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
  const h = await fixture(context)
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

test('explicit pause survives actual process restart and only exact operator release resumes the original participant', processOptions, async context => {
  const h = await fixture(context)
  const first = h.start()
  const initial = await h.awaitStatus(first, value => executions(value).some(item => item.phase === 'running'))
  const original = executions(initial)[0]!
  const explicitPauseId = randomUUID()

  const dispatch = async (args: string[], id: string) => {
    const command = parseOperatorCommand(args)
    assert.ok(typeof command === 'object')
    const result = await requestControl(h.config.runtimeDir, h.binding, command, id)
    return summarizeControl(command, result, id)
  }
  const pausedExplicit = await dispatch(['pause'], explicitPauseId)
  assert.ok('state' in pausedExplicit && pausedExplicit.state === 'completed')
  const replay = await dispatch(['operation', explicitPauseId], randomUUID())
  assert.ok('state' in replay && replay.state === 'completed')
  const summary = await dispatch(['status'], randomUUID())
  assert.deepEqual(summary.pauses, [{ reason: 'operator', operation_id: explicitPauseId }])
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

  const resumed = await dispatch(['resume', explicitPauseId], randomUUID())
  assert.ok('state' in resumed && resumed.state === 'completed')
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
  await waitFor(() => h.native.continuations.length > 0, 'the Host to continue the interrupted turn', () => second.error)
  assert.deepEqual(h.native.continuations.map(item => [item.executionId, item.predecessor]), [[original.executionId, 'original-turn']])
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

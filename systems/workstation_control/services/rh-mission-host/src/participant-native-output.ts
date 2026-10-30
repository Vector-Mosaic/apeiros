import { createHash } from 'node:crypto'

import type { ManagedParticipantCodeModeOperation, ManagedParticipantCodeModeOutcome, ManagedParticipantState } from '../../../packages/codex-thread-core/dist/index.js'
import type { JsonObject, ParticipantBinding } from './mission-bridge.js'
import type { ParticipantNativeExecution } from './participant-host.js'
import { ParticipantOperationCustody } from './participant-results.js'
import { ParticipantStateStore, type ParticipantCodeModeCollection, type ParticipantExecutionRecord } from './participant-state.js'

const hash = (value: string): string => createHash('sha256').update(value).digest('hex')
const collectionKey = (value: Pick<ParticipantCodeModeCollection, 'custodyId' | 'turnId' | 'callId' | 'cellId'>): string =>
  hash(JSON.stringify([value.custodyId, value.turnId, value.callId, value.cellId]))
const operationId = (executionId: string, key: string, ordinal: number): string =>
  hash(`${executionId}\0host-code-mode:${key}:${ordinal}`)
const record = (value: unknown): value is JsonObject => value !== null && typeof value === 'object' && !Array.isArray(value)
const sameJSON = (left: unknown, right: unknown): boolean => {
  if (left === right) return true
  if (Array.isArray(left) || Array.isArray(right)) return Array.isArray(left) && Array.isArray(right)
    && left.length === right.length && left.every((value, index) => sameJSON(value, right[index]))
  if (!record(left) || !record(right)) return false
  const keys = Object.keys(left)
  return keys.length === Object.keys(right).length && keys.every(key => Object.hasOwn(right, key) && sameJSON(left[key], right[key]))
}

/** Retains native output through the existing operation owner before release.
 * A Goal's completion is neither output collection nor scientific completion. */
export class ParticipantNativeOutputCustody {
  private readonly active = new Map<string, Promise<JsonObject>>()
  private readonly neverDispatched = new Set<string>()

  constructor(
    private readonly state: ParticipantStateStore,
    private readonly operations: ParticipantOperationCustody,
    private readonly boundary: (executionId: string) => ParticipantNativeExecution | undefined,
  ) {}

  collect(executionId: string): Promise<JsonObject> {
    const existing = this.active.get(executionId)
    if (existing) return existing
    const running = this.collectExecution(executionId).finally(() => {
      if (this.active.get(executionId) === running) this.active.delete(executionId)
    })
    this.active.set(executionId, running)
    return running
  }

  private execution(executionId: string): ParticipantExecutionRecord {
    const execution = this.state.snapshot().executions[executionId]
    if (!execution) throw new Error('participant_native_output_execution_unknown')
    return execution
  }

  private currentHead(executionId: string, key: string): ParticipantCodeModeCollection {
    const head = this.execution(executionId).nativeCodeModeCollections[key]
    if (!head || collectionKey(head) !== key) throw new Error('participant_native_output_collection_binding_invalid')
    return head
  }

  private async changeHead(executionId: string, key: string, expected: ParticipantCodeModeCollection,
    changes: Partial<ParticipantCodeModeCollection>): Promise<void> {
    await this.state.update(state => {
      const execution = state.executions[executionId]
      const current = execution?.nativeCodeModeCollections[key]
      if (!current || collectionKey(current) !== key || current.ordinal !== expected.ordinal
          || current.pendingOperationId !== expected.pendingOperationId || current.collected !== expected.collected) {
        throw new Error('participant_native_output_collection_changed')
      }
      execution.nativeCodeModeCollections[key] = { ...current, ...changes }
      execution.updatedAt = new Date().toISOString()
    })
  }

  private fresh(actual: ManagedParticipantState, execution: ParticipantExecutionRecord): boolean {
    return actual.freshness === 'fresh' && actual.executionId === execution.executionId
      && actual.threadId === execution.nativeThreadId && actual.control !== null
      && actual.control.executionId === execution.executionId
      && actual.control.custodyId === execution.nativeCustodyId
      && Array.isArray(actual.control.unresolvedCodeModeExecutions)
  }

  private async observeHeads(execution: ParticipantExecutionRecord, actual: ManagedParticipantState): Promise<void> {
    const custodyId = actual.control!.custodyId
    const cells = actual.control!.unresolvedCodeModeExecutions
    const additions = cells.map(cell => ({ custodyId, ...cell, ordinal: 0, pendingOperationId: null,
      lastRetainedOperationId: null, collected: false } satisfies ParticipantCodeModeCollection))
    const old = execution.nativeCodeModeCollections
    const resolvedNulls = Object.entries(old).filter(([, head]) => head.custodyId === custodyId && head.cellId === null
      && head.ordinal === 0 && !head.collected
      && head.pendingOperationId === null && head.lastRetainedOperationId === null
      && cells.filter(cell => cell.turnId === head.turnId && cell.callId === head.callId && cell.cellId !== null).length === 1
      && !cells.some(cell => cell.turnId === head.turnId && cell.callId === head.callId && cell.cellId === null))
    if (!additions.some(head => !old[collectionKey(head)]) && resolvedNulls.length === 0) return
    await this.state.update(state => {
      const current = state.executions[execution.executionId]
      if (!current || current.nativeThreadId !== execution.nativeThreadId || current.nativeCustodyId !== custodyId) {
        throw new Error('participant_native_output_execution_binding_changed')
      }
      for (const [key, previous] of resolvedNulls) {
        const retained = current.nativeCodeModeCollections[key]
        if (retained?.cellId === null && retained.custodyId === previous.custodyId
            && retained.pendingOperationId === null && retained.lastRetainedOperationId === null) {
          // This only replaces a never-dispatched unknown ID with the native
          // owner's exact ID for the same original turn/call. No receipt moves.
          delete current.nativeCodeModeCollections[key]
        }
      }
      for (const head of additions) current.nativeCodeModeCollections[collectionKey(head)] ??= head
      current.updatedAt = new Date().toISOString()
    })
  }

  private request(execution: ParticipantExecutionRecord, head: ParticipantCodeModeCollection, originalId: string): JsonObject {
    return { tool: 'host_code_mode_collection', source: { kind: 'host_native_execution_observation',
      execution_id: execution.executionId, native_thread_id: execution.nativeThreadId, custody_id: head.custodyId },
    operation: { operationId: originalId, action: 'poll', custodyId: head.custodyId,
      turnId: head.turnId, callId: head.callId, cellId: head.cellId } }
  }

  private matches(outcome: ManagedParticipantCodeModeOutcome, execution: ParticipantExecutionRecord,
    head: ParticipantCodeModeCollection, originalId: string): boolean {
    return outcome.executionId === execution.executionId && outcome.custodyId === head.custodyId
      && outcome.operationId === originalId && (outcome.result === null || (
        outcome.result.turnId === head.turnId && outcome.result.callId === head.callId
        && outcome.result.cellId === head.cellId))
  }

  private async collectExecution(executionId: string): Promise<JsonObject> {
    const receipts: JsonObject[] = [], pending: JsonObject[] = []
    const result = (): JsonObject => ({ status: pending.length === 0 ? 'ready' : 'pending', execution_id: executionId, receipts, pending })
    const execution = this.execution(executionId)
    const native = this.boundary(executionId)
    if (!native || execution.nativeThreadId === null || execution.nativeCustodyId === null) {
      pending.push({ reason: 'native_execution_custody_unavailable' })
      return result()
    }
    let actual: ManagedParticipantState
    try { actual = await native.readManagedParticipantState(execution.nativeThreadId) }
    catch { pending.push({ reason: 'native_execution_read_unavailable' }); return result() }
    if (!this.fresh(actual, execution)) { pending.push({ reason: 'native_execution_read_not_current' }); return result() }
    await this.observeHeads(execution, actual)
    const binding: ParticipantBinding = { participantId: execution.participantId, executionId, nativeThreadId: execution.nativeThreadId }
    // One pass per actual cell. A yielded response advances its head, but the
    // next poll belongs to a later ordinary wake, not a busy collection loop.
    for (const key of Object.keys(this.execution(executionId).nativeCodeModeCollections)) {
      let head = this.currentHead(executionId, key)
      if (head.collected) continue
      if (head.custodyId !== actual.control!.custodyId) {
        pending.push({ collection_key: key, reason: 'original_native_session_unavailable' }); continue
      }
      if (head.cellId === null) {
        pending.push({ collection_key: key, reason: 'native_cell_identity_unestablished' }); continue
      }
      if (head.pendingOperationId === null && !actual.control!.unresolvedCodeModeExecutions.some(cell =>
        cell.turnId === head.turnId && cell.callId === head.callId && cell.cellId === head.cellId)) {
        pending.push({ collection_key: key, reason: 'native_cell_presence_unestablished' }); continue
      }
      const originalId = operationId(executionId, key, head.ordinal)
      if (head.pendingOperationId !== null && head.pendingOperationId !== originalId) {
        throw new Error('participant_native_output_original_operation_changed')
      }
      const request = this.request(execution, head, originalId)
      const admitted = await this.operations.begin(originalId, binding, request)
      if (head.pendingOperationId === null) {
        await this.changeHead(executionId, key, head, { pendingOperationId: originalId })
        head = this.currentHead(executionId, key)
        // Only this process remembers an admission it has never dispatched.
        // A retained pending request after restart is not that knowledge.
        if (admitted.state === 'new') this.neverDispatched.add(originalId)
      }
      const poll = this.neverDispatched.delete(originalId)
      const operation: ManagedParticipantCodeModeOperation = { operationId: originalId,
        action: poll ? 'poll' : 'readOperation', custodyId: head.custodyId,
        turnId: head.turnId, callId: head.callId, cellId: head.cellId! }
      let observed: ManagedParticipantCodeModeOutcome
      try { observed = await native.controlManagedCodeMode(execution.nativeThreadId, operation) }
      catch { pending.push({ collection_key: key, operation_id: originalId, reason: 'native_collection_reply_unknown' }); continue }
      const hasOutput = observed.result !== null && record(observed.result.runtimeResponse)
      let retained = admitted.state === 'completed' ? admitted : null
      if (hasOutput && retained === null) {
        // Preserve even a response whose binding is subsequently found wrong.
        // It is an attributed received response, not a scientific contribution.
        await this.operations.complete(originalId, binding, request, observed as unknown as JsonObject)
        retained = { ...admitted, state: 'completed', response: observed as unknown as JsonObject, success: true }
      }
      if (retained?.state === 'completed') receipts.push({ collection_key: key, ordinal: head.ordinal,
        operation_id: originalId, reference: `participant-operation:${executionId}#${originalId}`,
        identity: `sha256:${retained.requestDigest}`, request_digest: retained.requestDigest, source: 'host_native_execution_observation' })
      if (!this.matches(observed, execution, head, originalId)) {
        pending.push({ collection_key: key, operation_id: originalId, reason: 'native_collection_response_binding_mismatch' }); continue
      }
      if (observed.state !== 'completed' || !hasOutput || observed.result!.source !== 'live' || retained?.state !== 'completed') {
        pending.push({ collection_key: key, operation_id: originalId, reason: observed.state === 'absent'
          ? 'original_collection_outcome_unknown' : 'native_collection_not_resolved' }); continue
      }
      const original = retained.response as unknown as ManagedParticipantCodeModeOutcome
      if (!this.matches(original, execution, head, originalId) || !original.result
          || original.result.source !== 'live' || original.result.terminal !== observed.result!.terminal
          || !sameJSON(original.result.runtimeResponse, observed.result!.runtimeResponse)) {
        pending.push({ collection_key: key, operation_id: originalId, reason: 'retained_native_output_differs' }); continue
      }
      await this.changeHead(executionId, key, head, { lastRetainedOperationId: originalId })
      head = this.currentHead(executionId, key)
      let acknowledged = observed
      if (!observed.result!.acknowledged) {
        try { acknowledged = await native.controlManagedCodeMode(execution.nativeThreadId, { ...operation, action: 'acknowledge' }) }
        catch { pending.push({ collection_key: key, operation_id: originalId, reason: 'native_collection_acknowledgement_unknown' }); continue }
      }
      if (!this.matches(acknowledged, execution, head, originalId) || acknowledged.state !== 'completed'
          || acknowledged.result?.acknowledged !== true || acknowledged.result.source !== 'live'
          || acknowledged.result.terminal !== original.result.terminal
          || !sameJSON(acknowledged.result.runtimeResponse, original.result.runtimeResponse)) {
        pending.push({ collection_key: key, operation_id: originalId, reason: 'native_collection_acknowledgement_not_resolved' }); continue
      }
      if (original.result.terminal) {
        await this.changeHead(executionId, key, head, { collected: true, pendingOperationId: null })
      } else {
        if (!Number.isSafeInteger(head.ordinal + 1)) throw new Error('participant_native_output_ordinal_exhausted')
        await this.changeHead(executionId, key, head, { ordinal: head.ordinal + 1, pendingOperationId: null })
        pending.push({ collection_key: key, operation_id: originalId, reason: 'native_cell_continues_after_retained_output' })
      }
    }
    // Confirm current native custody after acknowledgements. Old heads remain
    // available even when an accepted acknowledgement removed the live cell.
    try { actual = await native.readManagedParticipantState(execution.nativeThreadId) }
    catch { pending.push({ reason: 'native_collection_final_read_unavailable' }); return result() }
    if (!this.fresh(actual, this.execution(executionId))) pending.push({ reason: 'native_collection_final_read_not_current' })
    else if (actual.control!.unresolvedCodeModeExecutions.length !== 0 && pending.length === 0) {
      pending.push({ reason: 'native_output_custody_still_outstanding' })
    }
    return result()
  }
}

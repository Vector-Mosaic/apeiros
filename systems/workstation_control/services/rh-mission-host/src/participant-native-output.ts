import { createHash } from 'node:crypto'

import type { ManagedParticipantCodeModeOperation, ManagedParticipantCodeModeOutcome, ManagedParticipantState } from '../../../packages/codex-thread-core/dist/index.js'
import { participantDigest } from './participant-communications.js'
import type { JsonObject, ParticipantBinding } from './mission-bridge.js'
import type { ParticipantNativeExecution } from './participant-host.js'
import { ParticipantOperationCustody, type ParticipantOperationState } from './participant-results.js'
import { ParticipantStateStore, isCollectionSettled, matchesRuntimeFailureHead, unassignedRuntimeFailure, validateParticipantRecoveryReference,
  type ParticipantCodeModeCollection, type ParticipantCodeModeRuntimeFailure,
  type ParticipantExecutionRecord, type ParticipantRecoveryReference } from './participant-state.js'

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

type NativeOutputMember = Pick<ParticipantExecutionRecord, 'participantId' | 'executionId' | 'nativeThreadId'
  | 'nativeCustodyId' | 'nativeCodeModeCollections'> & { rootThreadId: string | null; parentThreadId: string | null }

function outputMember(execution: ParticipantExecutionRecord, nativeThreadId: string | null): NativeOutputMember | undefined {
  if (nativeThreadId === execution.nativeThreadId) return { ...execution, rootThreadId: execution.nativeThreadId, parentThreadId: null }
  const helper = nativeThreadId === null ? undefined : execution.nativeHelpers?.[nativeThreadId]
  if (!helper || helper.nativeThreadId !== nativeThreadId) return undefined
  return { ...helper, participantId: execution.participantId, executionId: execution.executionId, rootThreadId: execution.nativeThreadId }
}

/** Retains native output through the existing operation owner before release.
 * A Goal's completion is neither output collection nor scientific completion. */
export class ParticipantNativeOutputCustody {
  private readonly active = new Map<string, { promise: Promise<JsonObject>; terminateContinuing: boolean }>()
  private readonly neverDispatched = new Set<string>()

  constructor(
    private readonly state: ParticipantStateStore,
    private readonly operations: ParticipantOperationCustody,
    private readonly boundary: (executionId: string) => ParticipantNativeExecution | undefined,
  ) {}

  collect(executionId: string, options?: { terminateContinuing?: boolean }): Promise<JsonObject> {
    const terminateContinuing = options?.terminateContinuing === true
    const existing = this.active.get(executionId)
    if (existing) {
      if (terminateContinuing && !existing.terminateContinuing) {
        return existing.promise.then(
          () => this.collect(executionId, options),
          () => this.collect(executionId, options),
        )
      }
      return existing.promise
    }
    const entry = { promise: null as unknown as Promise<JsonObject>, terminateContinuing }
    entry.promise = this.collectExecution(executionId, terminateContinuing).finally(() => {
      if (this.active.get(executionId) === entry) this.active.delete(executionId)
    })
    this.active.set(executionId, entry)
    return entry.promise
  }

  /** The stopped recovery owner has validated and retained the exact negative poll and canonical
   * terminal result. This owner joins the original Host request before publishing that resolution;
   * it never obtains output, acknowledges a dead Session or completes the original pending poll. */
  async reconcileStoppedCollection(input: { executionId: string; collectionKey: string;
    expectedHead: ParticipantCodeModeCollection; recovery: ParticipantRecoveryReference; terminalResultSha256: string }): Promise<void> {
    input = structuredClone(input)
    if (this.active.has(input.executionId)) throw new Error('participant_native_output_collection_active')
    validateParticipantRecoveryReference(input.recovery)
    const execution = this.execution(input.executionId)
    const expected = structuredClone(input.expectedHead)
    if (!/^[a-f0-9]{64}$/.test(input.terminalResultSha256)) throw new Error('participant_native_output_cold_binding_invalid')
    const original = await this.validateStoppedCollection(execution, input.collectionKey, expected)
    await this.state.reconcileStoppedCollection({ executionId: input.executionId, collectionKey: input.collectionKey,
      expectedHead: expected, resolution: { kind: 'not_admitted_terminal_preserved', recovery: input.recovery,
        originalOperationId: original.operationId, terminalResultSha256: input.terminalResultSha256 } })
  }

  /** Read-only admission proof used before a cold operation mutates any owner.
   * The supplied execution is decoded by the stopped state reader under its
   * exclusive runtime lease; this method never loads a writable state snapshot. */
  async validateStoppedCollection(execution: ParticipantExecutionRecord, key: string,
    expectedHead: ParticipantCodeModeCollection): Promise<ParticipantOperationState> {
    const expected = structuredClone(expectedHead)
    const originalId = operationId(execution.executionId, key, expected.ordinal)
    const actual = execution.nativeCodeModeCollections[key]
    const retained = actual ? { ...actual } : null
    if (retained) delete retained.resolution
    if (execution.nativeThreadId === null || execution.nativeCustodyId !== expected.custodyId
        || collectionKey(expected) !== key || expected.pendingOperationId !== originalId
        || expected.cellId === null || expected.collected || expected.resolution !== undefined
        || !sameJSON(retained, expected)) throw new Error('participant_native_output_cold_binding_invalid')
    const binding: ParticipantBinding = { participantId: execution.participantId, executionId: execution.executionId,
      nativeThreadId: execution.nativeThreadId }
    const original = await this.operations.read(originalId, binding)
    if (original.state !== 'pending' || !sameJSON(original.request, this.request(execution, expected, originalId))) {
      throw new Error('participant_native_output_cold_original_changed')
    }
    return original
  }

  /** Reopen every original poll under the selected root or helper's own binding.
   * A durably admitted tail can still be pending when its service exits. */
  async readInterruptedYields(execution: ParticipantExecutionRecord, nativeThreadId: string, key: string,
    options?: { interruptedMissingCell?: boolean; runtimeFailure?: ParticipantCodeModeRuntimeFailure }) {
    const member = outputMember(execution, nativeThreadId)
    const head = member?.nativeCodeModeCollections[key]
    if (!member || !head || !execution.nativeThreadId || !member.nativeCustodyId || member.nativeCustodyId !== head.custodyId
        || head.collected !== false || collectionKey(head) !== key) throw new Error('participant_interrupted_output_head_changed')
    const caller = { participantId: execution.participantId, executionId: execution.executionId, nativeThreadId }
    if (options?.runtimeFailure !== undefined) {
      if (options.interruptedMissingCell !== undefined || Object.hasOwn(head, 'resolution')
          || !matchesRuntimeFailureHead(head, options.runtimeFailure)) throw new Error('participant_interrupted_output_head_changed')
      const id = operationId(execution.executionId, key, 0)
      const original = await this.operations.readIfAdmitted(id, caller)
      if (unassignedRuntimeFailure(options.runtimeFailure)) {
        if (options.runtimeFailure === 'interrupted_before_assignment' && nativeThreadId === execution.nativeThreadId) {
          throw new Error('participant_interrupted_output_head_changed')
        }
        // Absence is checked under the actual caller even when the head has no
        // operation ID. Admission can precede publication of that ID.
        if (original !== null) throw new Error('participant_interrupted_output_poll_changed')
        return []
      }
      if (head.pendingOperationId !== id || !original || original.state !== 'pending'
          || original.nativeSource !== undefined || original.response !== undefined || original.success !== undefined
          || !sameJSON(original.request, this.request(member, head, id, 'poll'))) {
        throw new Error('participant_interrupted_output_poll_changed')
      }
      return [{ ordinal: 0, id, state: 'pending', request_digest: original.requestDigest }]
    }
    if (options?.interruptedMissingCell === true) {
      if (head.cellId === null || head.ordinal !== 0 || head.lastRetainedOperationId !== null
          || head.pendingAction !== undefined || !/^(?:g\d+:)?\d+$/.test(head.cellId)) {
        throw new Error('participant_interrupted_output_head_changed')
      }
      const id = operationId(execution.executionId, key, 0)
      if (head.pendingOperationId !== id) throw new Error('participant_interrupted_output_poll_changed')
      const original = await this.operations.read(id, caller)
      if (original.nativeSource !== undefined || !sameJSON(original.request, this.request(member, head, id, 'poll'))) {
        throw new Error('participant_interrupted_output_poll_changed')
      }
      const outcome = original.response as unknown as ManagedParticipantCodeModeOutcome | undefined
      const result = outcome?.result
      const missing = result?.runtimeResponse?.Result
      const expectedError = `exec cell ${head.cellId.replace(/^g\d+:/, '')} not found`
      if (original.success !== true || original.state !== 'completed' || !outcome || outcome.state !== 'completed'
          || outcome.reason !== 'native_code_mode_cell_missing' || !this.matches(outcome, member, head, id)
          || result?.source !== 'missing' || result.terminal !== false || result.acknowledged !== false
          || !record(result.runtimeResponse) || Object.keys(result.runtimeResponse).length !== 1
          || !Object.hasOwn(result.runtimeResponse, 'Result') || !record(missing)
          || missing.cell_id !== head.cellId || missing.error_text !== expectedError
          || !Array.isArray(missing.content_items)) {
        throw new Error('participant_interrupted_output_original_not_missing')
      }
      return [{ ordinal: 0, id, state: 'missing_cell', request_digest: original.requestDigest, response_digest: participantDigest(original.response) }]
    }
    if (head.cellId === null || !Number.isSafeInteger(head.ordinal) || head.ordinal < 1) {
      throw new Error('participant_interrupted_output_head_changed')
    }
    const polls = []
    for (let ordinal = 0; ordinal <= head.ordinal; ordinal++) {
      const id = operationId(execution.executionId, key, ordinal), tail = ordinal === head.ordinal
      const original = tail && head.pendingOperationId === null
        ? await this.operations.readIfAdmitted(id, caller) : await this.operations.read(id, caller)
      if (original === null) break
      const expectedAction = tail ? (head.pendingAction ?? 'poll') : 'poll'
      const requestMatches = sameJSON(original.request, this.request(member, head, id, expectedAction))
        || (tail && head.pendingOperationId === null && original.state === 'pending'
          && sameJSON(original.request, this.request(member, head, id, 'terminate')))
      if (original.nativeSource !== undefined || !requestMatches
          || (tail && head.pendingOperationId !== null && head.pendingOperationId !== id)) {
        throw new Error('participant_interrupted_output_poll_changed')
      }
      if (original.state === 'pending' && tail) {
        polls.push({ordinal, id, state:'pending', request_digest: original.requestDigest})
        break
      }
      const outcome = original.response as unknown as ManagedParticipantCodeModeOutcome | undefined
      const result = outcome?.result, yielded = result?.runtimeResponse?.Yielded
      if (original.success !== true || original.state !== 'completed' || !outcome || outcome.state !== 'completed' || outcome.reason !== null
          || !this.matches(outcome, member, head, id) || result?.source !== 'live' || result.terminal !== false
          || typeof result.acknowledged !== 'boolean' || !record(yielded) || yielded.cell_id !== head.cellId || !Array.isArray(yielded.content_items)
          || !result.runtimeResponse || Object.keys(result.runtimeResponse).length !== 1) {
        throw new Error('participant_interrupted_output_original_not_yielded')
      }
      polls.push({ordinal, id, state:'yielded', request_digest: original.requestDigest, response_digest: participantDigest(original.response)})
    }
    const last = polls.find(poll => poll.id === head.lastRetainedOperationId)
    if (!last || last.state !== 'yielded' || (last.ordinal !== head.ordinal - 1 && last.ordinal !== head.ordinal)) {
      throw new Error('participant_interrupted_output_last_result_changed')
    }
    return polls
  }

  async reconcileInterruptedCollection(input: { executionId: string; nativeThreadId: string; collectionKey: string;
    expectedHead: ParticipantCodeModeCollection; originalYieldsSha256: string; recovery: ParticipantRecoveryReference;
    interruptedMissingCell?: true; runtimeFailure?: ParticipantCodeModeRuntimeFailure }) {
    input = structuredClone(input)
    if (this.active.has(input.executionId)) throw new Error('participant_native_output_collection_active')
    validateParticipantRecoveryReference(input.recovery)
    const missingCell = input.interruptedMissingCell === true
    if (input.interruptedMissingCell !== undefined && !missingCell) throw new Error('participant_interrupted_output_head_changed')
    const { interruptedMissingCell, runtimeFailure, ...reconcileInput } = input
    const resolution = { kind: 'interrupted_by_service_closure' as const,
      recovery: input.recovery, originalYieldsSha256: input.originalYieldsSha256,
      ...(missingCell ? { interruptedMissingCell: true as const } : {}),
      ...(runtimeFailure !== undefined ? { runtimeFailure } : {}) }
    const execution = this.execution(input.executionId)
    if (runtimeFailure !== undefined) {
      const head = outputMember(execution, input.nativeThreadId)?.nativeCodeModeCollections[input.collectionKey]
      if (head?.resolution !== undefined) {
        if (!sameJSON(head, { ...input.expectedHead, resolution })) throw new Error('participant_interrupted_output_head_changed')
        // The detached read can replay only this exact receipt. Recheck the
        // original admission below, leaving the stored resolution untouched.
        delete head.resolution
      }
    }
    const polls = await this.readInterruptedYields(execution, input.nativeThreadId, input.collectionKey,
      { interruptedMissingCell, runtimeFailure })
    if (participantDigest(polls) !== input.originalYieldsSha256) throw new Error('participant_interrupted_output_yields_changed')
    await this.state.reconcileStoppedCollection({ ...reconcileInput, resolution })
  }

  private execution(executionId: string): ParticipantExecutionRecord {
    // Stopped recovery can remove a resolution from this detached copy to
    // revalidate an original poll. It must never mutate a published head.
    const execution = this.state.readExecution(executionId)
    if (!execution) throw new Error('participant_native_output_execution_unknown')
    return execution
  }

  // Live collection reads each member from the current frozen publication.
  // A new lookup after each await sees any intervening head or custody change.
  private published(executionId: string): Readonly<ParticipantExecutionRecord> {
    const execution = this.state.executionForPoll(executionId)
    if (!execution) throw new Error('participant_native_output_execution_unknown')
    return execution
  }

  private member(executionId: string, memberThreadId?: string): NativeOutputMember {
    const execution = this.published(executionId)
    const member = outputMember(execution, memberThreadId ?? execution.nativeThreadId)
    if (!member) throw new Error('participant_native_output_helper_unknown')
    return member
  }

  private currentHead(executionId: string, key: string, memberThreadId?: string): ParticipantCodeModeCollection {
    const head = this.member(executionId, memberThreadId).nativeCodeModeCollections[key]
    if (!head || collectionKey(head) !== key) throw new Error('participant_native_output_collection_binding_invalid')
    return head
  }

  private async changeHead(executionId: string, key: string, expected: ParticipantCodeModeCollection,
    changes: Partial<ParticipantCodeModeCollection>, memberThreadId?: string): Promise<void> {
    await this.state.updateExecution(executionId, execution => {
      const owner = memberThreadId === undefined ? execution : execution?.nativeHelpers?.[memberThreadId]
      const current = owner?.nativeCodeModeCollections[key]
      if (!execution || !owner || !current || collectionKey(current) !== key || current.ordinal !== expected.ordinal
          || current.pendingOperationId !== expected.pendingOperationId || current.collected !== expected.collected) {
        throw new Error('participant_native_output_collection_changed')
      }
      const next: ParticipantCodeModeCollection = { ...current, ...changes }
      if (next.pendingOperationId === null && changes.pendingAction === undefined) delete next.pendingAction
      owner!.nativeCodeModeCollections[key] = next
      execution.updatedAt = new Date().toISOString()
    })
  }

  private fresh(actual: ManagedParticipantState, execution: NativeOutputMember): boolean {
    return actual.freshness === 'fresh' && actual.executionId === execution.executionId
      && actual.threadId === execution.nativeThreadId && actual.control !== null
      && actual.control.executionId === execution.executionId
      && actual.control.custodyId === execution.nativeCustodyId
      && (execution.parentThreadId === null || actual.internalHelperParentThreadId === execution.parentThreadId)
      && Array.isArray(actual.control.unresolvedCodeModeExecutions)
  }

  private async observeHeads(execution: NativeOutputMember, actual: ManagedParticipantState, memberThreadId?: string): Promise<void> {
    const custodyId = actual.control!.custodyId
    const cells = actual.control!.unresolvedCodeModeExecutions
    const additions = cells.map(cell => ({ custodyId, ...cell, ordinal: 0, pendingOperationId: null,
      lastRetainedOperationId: null, collected: false } satisfies ParticipantCodeModeCollection))
    const old = execution.nativeCodeModeCollections
    const resolvedNulls = Object.entries(old).filter(([, head]) => head.custodyId === custodyId && head.cellId === null
      && head.ordinal === 0 && !isCollectionSettled(head)
      && head.pendingOperationId === null && head.lastRetainedOperationId === null
      && cells.filter(cell => cell.turnId === head.turnId && cell.callId === head.callId && cell.cellId !== null).length === 1
      && !cells.some(cell => cell.turnId === head.turnId && cell.callId === head.callId && cell.cellId === null))
    if (!additions.some(head => !old[collectionKey(head)]) && resolvedNulls.length === 0) return
    await this.state.updateExecution(execution.executionId, current => {
      const owner = memberThreadId === undefined ? current : current?.nativeHelpers?.[memberThreadId]
      if (!current || !owner || owner.nativeThreadId !== execution.nativeThreadId || owner.nativeCustodyId !== custodyId) {
        throw new Error('participant_native_output_execution_binding_changed')
      }
      for (const [key, previous] of resolvedNulls) {
        const retained = owner.nativeCodeModeCollections[key]
        if (retained?.cellId === null && retained.custodyId === previous.custodyId && !isCollectionSettled(retained)
            && retained.pendingOperationId === null && retained.lastRetainedOperationId === null) {
          // This only replaces a never-dispatched unknown ID with the native
          // owner's exact ID for the same original turn/call. No receipt moves.
          delete owner.nativeCodeModeCollections[key]
        }
      }
      for (const head of additions) owner.nativeCodeModeCollections[collectionKey(head)] ??= head
      current.updatedAt = new Date().toISOString()
    })
  }

  private request(execution: Pick<NativeOutputMember, 'executionId' | 'nativeThreadId'> & Partial<Pick<NativeOutputMember, 'rootThreadId' | 'parentThreadId'>>,
    head: ParticipantCodeModeCollection, originalId: string, action: 'poll' | 'terminate' = head.pendingAction ?? 'poll'): JsonObject {
    return { tool: 'host_code_mode_collection', source: { kind: 'host_native_execution_observation',
      execution_id: execution.executionId, native_thread_id: execution.nativeThreadId, custody_id: head.custodyId,
      ...(execution.parentThreadId == null ? {} : { root_native_thread_id: execution.rootThreadId,
        parent_native_thread_id: execution.parentThreadId }) },
    operation: { operationId: originalId, action, custodyId: head.custodyId,
      turnId: head.turnId, callId: head.callId, cellId: head.cellId } }
  }

  private matches(outcome: ManagedParticipantCodeModeOutcome, execution: NativeOutputMember,
    head: ParticipantCodeModeCollection, originalId: string): boolean {
    return outcome.executionId === execution.executionId && outcome.custodyId === head.custodyId
      && outcome.operationId === originalId && (outcome.result === null || (
        outcome.result.turnId === head.turnId && outcome.result.callId === head.callId
        && outcome.result.cellId === head.cellId))
  }

  private async collectExecution(executionId: string, terminateContinuing: boolean): Promise<JsonObject> {
    const root = await this.collectMember(executionId, undefined, terminateContinuing)
    const receipts = root.receipts as JsonObject[], pending = root.pending as JsonObject[]
    for (const helper of Object.values(this.published(executionId).nativeHelpers ?? {})) {
      if (helper.closedNativeCustodies[helper.nativeCustodyId]
          && Object.values(helper.nativeCodeModeCollections).every(isCollectionSettled)) continue
      const member = await this.collectMember(executionId, helper.nativeThreadId, terminateContinuing)
      for (const receipt of member.receipts as JsonObject[]) receipts.push({ ...receipt, native_thread_id: helper.nativeThreadId })
      for (const reason of member.pending as JsonObject[]) pending.push({ ...reason, native_thread_id: helper.nativeThreadId })
    }
    return { ...root, status: pending.length === 0 ? 'ready' : 'pending', receipts, pending }
  }

  private async collectMember(executionId: string, memberThreadId?: string, terminateContinuing = false): Promise<JsonObject> {
    const receipts: JsonObject[] = [], pending: JsonObject[] = []
    const result = (): JsonObject => ({ status: pending.length === 0 ? 'ready' : 'pending', execution_id: executionId, receipts, pending })
    const execution = this.member(executionId, memberThreadId)
    const native = this.boundary(executionId)
    if (!native || execution.nativeThreadId === null || execution.nativeCustodyId === null) {
      pending.push({ reason: 'native_execution_custody_unavailable' })
      return result()
    }
    let actual: ManagedParticipantState
    try { actual = await native.readManagedParticipantState(execution.nativeThreadId) }
    catch { pending.push({ reason: 'native_execution_read_unavailable' }); return result() }
    if (memberThreadId !== undefined && actual.internalHelperClosed === true) {
      // Native retirement is an execution fact; its original Host closure basis
      // must be reconciled before an absent live cell can mean collected output.
      pending.push({ reason: 'native_helper_retirement_not_reconciled' })
      return result()
    }
    if (!this.fresh(actual, execution)) { pending.push({ reason: 'native_execution_read_not_current' }); return result() }
    const familyGeneration = actual.control!.helperGeneration
    if (memberThreadId === undefined && actual.control?.helpersCoverage !== undefined) {
      const control = actual.control
      if (control.helpersCoverage !== 'current_family_incarnation' || !Array.isArray(control.helperMembers)
          || !Array.isArray(actual.internalHelpers) || actual.internalHelpers.length !== control.helperMembers.length
          || control.helperMembers.some(member => !actual.internalHelpers!.some(helper => helper.threadId === member.threadId
            && helper.internalHelperParentThreadId === member.parentThreadId && helper.control?.custodyId === member.custodyId))) {
        pending.push({ reason: 'native_helper_census_not_current' }); return result()
      }
      try {
        await this.state.reconcileNativeHelpers({ executionId, rootNativeThreadId: execution.nativeThreadId,
          rootCustodyId: control.custodyId, members: control.helperMembers })
      } catch {
        pending.push({ reason: 'original_native_helper_custody_unresolved' }); return result()
      }
    }
    // Establish the census only after native tool admission is held and drained.
    // An execute/wait handler clears an ordinarily collected terminal cell before
    // releasing its tool admission. Observing it earlier can retain a head whose
    // subsequent original poll is rejected before native collection admission.
    // A previous owner collection can also outlive its RPC, so let that actual
    // owner finish before taking this census. This collector is single-flight
    // per execution; it does not create a second consuming control meanwhile.
    if (!actual.control!.held || actual.control!.admittedTools !== 0
        || actual.control!.activeOwnerOperations !== 0
        || (actual.control!.helpersCoverage !== undefined && (actual.control!.familyAdmittedTools !== 0
          || actual.control!.familyActiveOwnerOperations !== 0))) {
      pending.push({ reason: 'native_collection_admission_not_settled' })
      return result()
    }
    await this.observeHeads(execution, actual, memberThreadId)
    const binding: ParticipantBinding = { participantId: execution.participantId, executionId, nativeThreadId: execution.nativeThreadId }
    // One pass per actual cell. A yielded response advances its head, but the
    // next poll belongs to a later ordinary wake, not a busy collection loop.
    const runStep = async (
      key: string,
      initialHead: ParticipantCodeModeCollection,
      action: 'poll' | 'terminate',
    ): Promise<{ outcome: 'settled' | 'continued' | 'pending'; head: ParticipantCodeModeCollection; operationId: string }> => {
      let head = initialHead
      const originalId = operationId(executionId, key, head.ordinal)
      if (head.pendingOperationId !== null && head.pendingOperationId !== originalId) {
        throw new Error('participant_native_output_original_operation_changed')
      }
      const request = this.request(execution, head, originalId, action)
      const admitted = await this.operations.begin(originalId, binding, request)
      if (head.pendingOperationId === null) {
        await this.changeHead(executionId, key, head, action === 'terminate'
          ? { pendingOperationId: originalId, pendingAction: 'terminate' }
          : { pendingOperationId: originalId }, memberThreadId)
        head = this.currentHead(executionId, key, memberThreadId)
        // Only this process remembers an admission it has never dispatched.
        // A retained pending request after restart is not that knowledge.
        if (admitted.state === 'new') this.neverDispatched.add(originalId)
      }
      const dispatchFresh = this.neverDispatched.delete(originalId)
      const operation: ManagedParticipantCodeModeOperation = { operationId: originalId,
        action: dispatchFresh ? action : 'readOperation', custodyId: head.custodyId,
        turnId: head.turnId, callId: head.callId, cellId: head.cellId! }
      let observed: ManagedParticipantCodeModeOutcome
      try { observed = await native.controlManagedCodeMode(execution.nativeThreadId!, operation) }
      catch { pending.push({ collection_key: key, operation_id: originalId, reason: 'native_collection_reply_unknown' }); return { outcome: 'pending', head, operationId: originalId } }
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
        pending.push({ collection_key: key, operation_id: originalId, reason: 'native_collection_response_binding_mismatch' }); return { outcome: 'pending', head, operationId: originalId }
      }
      if (observed.state !== 'completed' || !hasOutput || observed.result!.source !== 'live' || retained?.state !== 'completed') {
        pending.push({ collection_key: key, operation_id: originalId, reason: observed.state === 'absent'
          ? 'original_collection_outcome_unknown' : 'native_collection_not_resolved' }); return { outcome: 'pending', head, operationId: originalId }
      }
      const original = retained.response as unknown as ManagedParticipantCodeModeOutcome
      if (!this.matches(original, execution, head, originalId) || !original.result
          || original.result.source !== 'live' || original.result.terminal !== observed.result!.terminal
          || !sameJSON(original.result.runtimeResponse, observed.result!.runtimeResponse)) {
        pending.push({ collection_key: key, operation_id: originalId, reason: 'retained_native_output_differs' }); return { outcome: 'pending', head, operationId: originalId }
      }
      await this.changeHead(executionId, key, head, { lastRetainedOperationId: originalId }, memberThreadId)
      head = this.currentHead(executionId, key, memberThreadId)
      let acknowledged = observed
      if (!observed.result!.acknowledged) {
        try { acknowledged = await native.controlManagedCodeMode(execution.nativeThreadId!, { ...operation, action: 'acknowledge' }) }
        catch { pending.push({ collection_key: key, operation_id: originalId, reason: 'native_collection_acknowledgement_unknown' }); return { outcome: 'pending', head, operationId: originalId } }
      }
      if (!this.matches(acknowledged, execution, head, originalId) || acknowledged.state !== 'completed'
          || acknowledged.result?.acknowledged !== true || acknowledged.result.source !== 'live'
          || acknowledged.result.terminal !== original.result.terminal
          || !sameJSON(acknowledged.result.runtimeResponse, original.result.runtimeResponse)) {
        pending.push({ collection_key: key, operation_id: originalId, reason: 'native_collection_acknowledgement_not_resolved' }); return { outcome: 'pending', head, operationId: originalId }
      }
      if (original.result.terminal) {
        await this.changeHead(executionId, key, head, { collected: true, pendingOperationId: null }, memberThreadId)
        return { outcome: 'settled', head: this.currentHead(executionId, key, memberThreadId), operationId: originalId }
      }
      if (!Number.isSafeInteger(head.ordinal + 1)) throw new Error('participant_native_output_ordinal_exhausted')
      await this.changeHead(executionId, key, head, { ordinal: head.ordinal + 1, pendingOperationId: null }, memberThreadId)
      return { outcome: 'continued', head: this.currentHead(executionId, key, memberThreadId), operationId: originalId }
    }
    const heads = this.member(executionId, memberThreadId).nativeCodeModeCollections
    for (const [key, retainedHead] of Object.entries(heads)) {
      if (isCollectionSettled(retainedHead)) {
        if (collectionKey(retainedHead) !== key) throw new Error('participant_native_output_collection_binding_invalid')
        continue
      }
      const head = this.currentHead(executionId, key, memberThreadId)
      if (isCollectionSettled(head)) continue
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
      const initialAction: 'poll' | 'terminate' = head.pendingOperationId !== null ? (head.pendingAction ?? 'poll') : 'poll'
      const first = await runStep(key, head, initialAction)
      if (first.outcome === 'continued') {
        if (terminateContinuing && initialAction === 'poll') {
          const terminated = await runStep(key, first.head, 'terminate')
          if (terminated.outcome === 'continued') {
            pending.push({ collection_key: key, operation_id: terminated.operationId, reason: 'native_cell_continues_after_retained_output' })
          }
        } else {
          pending.push({ collection_key: key, operation_id: first.operationId, reason: 'native_cell_continues_after_retained_output' })
        }
      }
    }
    // Confirm current native custody after acknowledgements. Old heads remain
    // available even when an accepted acknowledgement removed the live cell.
    try { actual = await native.readManagedParticipantState(execution.nativeThreadId) }
    catch { pending.push({ reason: 'native_collection_final_read_unavailable' }); return result() }
    if (!this.fresh(actual, this.member(executionId, memberThreadId))) pending.push({ reason: 'native_collection_final_read_not_current' })
    else if (familyGeneration !== undefined && (actual.control!.helperGeneration !== familyGeneration
        || actual.control!.familyAdmittedTools !== 0 || actual.control!.familyActiveOwnerOperations !== 0)) {
      pending.push({ reason: 'native_collection_family_changed' })
    }
    else if (actual.control!.unresolvedCodeModeExecutions.length !== 0 && pending.length === 0) {
      pending.push({ reason: 'native_output_custody_still_outstanding' })
    }
    return result()
  }
}

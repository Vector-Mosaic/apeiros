import { createHash } from 'node:crypto'
import { isDeepStrictEqual } from 'node:util'

import type { ManagedParticipantHelperRetirement, ManagedParticipantState } from '../../../packages/codex-thread-core/dist/index.js'
import type { JsonObject, ParticipantBinding } from './mission-bridge.js'
import type { ParticipantNativeExecution } from './participant-host.js'
import type { ParticipantNativeOutputCustody } from './participant-native-output.js'
import { ParticipantOperationCustody, type ParticipantOperationState } from './participant-results.js'
import { ParticipantStateStore, isCollectionSettled, type ParticipantClosedNativeCustody,
  type ParticipantExecutionRecord, type ParticipantNativeHelperCustody } from './participant-state.js'

type CloseBasis = Omit<ParticipantClosedNativeCustody, 'closedAt'>
type RetirementRequest = { tool: 'host_native_helper_retirement'; source: {
  execution_id: string; root_native_thread_id: string; root_custody_id: string;
  native_thread_id: string; parent_native_thread_id: string; custody_id: string;
}; basis: CloseBasis }
type FamilyMember = { threadId: string; parentThreadId: string; custodyId: string; closed?: boolean }
const object = (value: unknown): value is Record<string, unknown> => value !== null && typeof value === 'object' && !Array.isArray(value)
const identity = (executionId: string, helper: ParticipantNativeHelperCustody): string => createHash('sha256')
  .update(JSON.stringify(['host-native-helper-retirement-v1', executionId, helper.nativeThreadId, helper.nativeCustodyId])).digest('hex')

function familyLineage(members: readonly FamilyMember[]): Map<string, string[]> {
  const index = new Map(members.map(member => [member.threadId, member]))
  const lineage = new Map<string, string[]>()
  for (const { threadId, parentThreadId } of members) {
    const ancestors: string[] = [], seen = new Set<string>([threadId])
    let parent: string | undefined = parentThreadId
    while (parent !== undefined) {
      if (seen.has(parent)) throw new Error('Native helper retirement found cyclic lineage')
      ancestors.push(parent); seen.add(parent)
      parent = index.get(parent)?.parentThreadId
    }
    lineage.set(threadId, ancestors)
  }
  return lineage
}

function hasOpenDescendant(threadId: string, lineage: ReadonlyMap<string, string[]>, closed: ReadonlySet<string>): boolean {
  for (const [child, ancestors] of lineage) if (!closed.has(child) && ancestors.includes(threadId)) return true
  return false
}

/** Settles completed internal executions through their original owners. It never
 * grants scientific authority, releases a pause, or retires an active helper. */
export class ParticipantHelperRetirement {
  private readonly active = new Map<string, Promise<JsonObject>>()

  constructor(
    private readonly state: ParticipantStateStore,
    private readonly operations: ParticipantOperationCustody,
    private readonly output: ParticipantNativeOutputCustody,
    private readonly boundary: (executionId: string) => ParticipantNativeExecution | undefined,
    private readonly beforeHelperRetirement?: (family: ManagedParticipantState) => Promise<void>,
  ) {}

  reconcile(executionId: string): Promise<JsonObject> {
    const prior = this.active.get(executionId)
    if (prior) return prior
    const running = this.run(executionId).finally(() => {
      if (this.active.get(executionId) === running) this.active.delete(executionId)
    })
    this.active.set(executionId, running)
    return running
  }

  private execution(executionId: string): ParticipantExecutionRecord {
    const execution = this.state.readExecution(executionId)
    if (!execution) throw new Error('Native helper retirement has no parent execution')
    return execution
  }

  private binding(execution: ParticipantExecutionRecord): ParticipantBinding {
    if (!execution.nativeThreadId) throw new Error('Native helper retirement has no parent native identity')
    return { participantId: execution.participantId, executionId: execution.executionId, nativeThreadId: execution.nativeThreadId }
  }

  private async original(operationId: string, binding: ParticipantBinding): Promise<ParticipantOperationState | null> {
    try { return await this.operations.read(operationId, binding) }
    catch (error) { if ((error as NodeJS.ErrnoException).code === 'ENOENT') return null; throw error }
  }

  private requestBasis(original: ParticipantOperationState, execution: ParticipantExecutionRecord,
    helper: ParticipantNativeHelperCustody): RetirementRequest {
    const request = original.request
    if (!object(request) || request.tool !== 'host_native_helper_retirement' || !object(request.source) || !object(request.basis)) {
      throw new Error('Original native helper retirement has no retained close basis')
    }
    const source = request.source, basis = request.basis
    if (source.execution_id !== execution.executionId || source.root_native_thread_id !== execution.nativeThreadId
        || typeof source.root_custody_id !== 'string' || !source.root_custody_id
        || source.native_thread_id !== helper.nativeThreadId || source.parent_native_thread_id !== helper.parentThreadId
        || source.custody_id !== helper.nativeCustodyId || basis.executionId !== execution.executionId
        || basis.nativeThreadId !== helper.nativeThreadId || basis.custodyId !== helper.nativeCustodyId
        || !Number.isSafeInteger(basis.finalCommandSequence) || (basis.finalCommandSequence as number) < 0
        || !Array.isArray(basis.commands) || Object.hasOwn(basis, 'closedAt')) {
      throw new Error('Original native helper retirement changed its exact custody')
    }
    return request as unknown as RetirementRequest
  }

  private matches(receipt: unknown, originalId: string, request: RetirementRequest): receipt is ManagedParticipantHelperRetirement {
    return object(receipt) && receipt.operationId === originalId && receipt.threadId === request.basis.nativeThreadId
      && receipt.parentThreadId === request.source.parent_native_thread_id && receipt.custodyId === request.basis.custodyId
      && receipt.closed === true && receipt.state === 'closed' && receipt.finalCommandSequence === request.basis.finalCommandSequence
  }

  private settled(helper: ManagedParticipantState): boolean {
    const control = helper.control
    return helper.freshness === 'fresh' && helper.internalHelperClosed !== true && helper.activeTurnId === null
      && helper.latestTurn !== null && ['completed', 'failed', 'interrupted'].includes(helper.latestTurn.status)
      && helper.goal === null && helper.pendingOwnerOperations === 0 && helper.uncertainInputs.length === 0
      && helper.commandCoverage !== 'recovered_partial' && control !== null && control.held && !control.unsupportedReason
      && control.admittedTools === 0 && control.activeInference === 0 && control.activeOwnerOperations === 0
      && control.waitingInference === 0 && control.unresolvedCodeModeExecutions.length === 0
      && helper.commands.every(command => (command.status === 'declined' && command.processId === null)
        || (['completed', 'failed'].includes(command.status) && command.descendantStatus === 'settled'))
  }

  private async completeOriginal(execution: ParticipantExecutionRecord, helper: ParticipantNativeHelperCustody,
    original: ParticipantOperationState, receipt: ManagedParticipantHelperRetirement): Promise<ParticipantClosedNativeCustody> {
    const request = this.requestBasis(original, execution, helper)
    if (!this.matches(receipt, original.operationId, request)) throw new Error('Native helper retirement receipt differs from retained proof')
    let closed: ParticipantClosedNativeCustody
    if (original.state === 'completed') {
      const response = original.response
      if (original.success === false || !object(response) || !this.matches(response.receipt, original.operationId, request) || !object(response.closed)
          || typeof response.closed.closedAt !== 'string' || !Number.isFinite(Date.parse(response.closed.closedAt))) {
        throw new Error('Completed helper retirement has no exact retained closure')
      }
      closed = response.closed as unknown as ParticipantClosedNativeCustody
      const { closedAt: _closedAt, ...basis } = closed
      if (!isDeepStrictEqual(basis, request.basis)) throw new Error('Completed helper retirement changed its close basis')
    } else {
      closed = { ...request.basis, closedAt: new Date().toISOString() }
      await this.operations.complete(original.operationId, this.binding(execution), request,
        { receipt, closed } as unknown as JsonObject)
    }
    return closed
  }

  /** Only the just-read, fully idle, held materialization can avoid another family
   * traversal. A changed owner, partial helper recovery, an in-flight retirement
   * or even one possible effect takes the ordinary reconcile and readback path. */
  heldCensusSettled(id: string, boundary: ParticipantNativeExecution, family: ManagedParticipantState): boolean {
    const c = family.control
    if (this.active.has(id) || this.boundary(id) !== boundary || family.executionId !== id
        || family.freshness !== 'fresh' || !c?.held || c.unsupportedReason
        || c.helpersCoverage !== 'current_family_incarnation' || c.familyAdmittedTools !== 0
        || c.familyActiveOwnerOperations !== 0 || c.familyActiveInference !== 0 || c.familyWaitingInference !== 0
        || family.pendingOwnerOperations || family.uncertainInputs.length || !c.helperMembers
        || !family.internalHelpers || c.helperMembers.length !== family.internalHelpers.length) return false
    const execution = this.execution(id)
    if (execution.nativeCustodyId !== c.custodyId || execution.nativeThreadId !== family.threadId) return false
    const members = new Map(c.helperMembers.map(member => [member.threadId, member]))
    if (members.size !== c.helperMembers.length) return false
    for (const helper of family.internalHelpers) {
      const member = members.get(helper.threadId)
      if (!member || helper.executionId !== id || helper.freshness !== 'fresh' || helper.commandCoverage === 'recovered_partial'
          || helper.internalHelperParentThreadId !== member.parentThreadId || helper.control?.custodyId !== member.custodyId
          || helper.internalHelperClosed !== member.closed || !helper.control.held) return false
      members.delete(helper.threadId)
    }
    return !this.hasCandidate(execution, family, c.helperMembers)
  }

  private hasCandidate(execution: ParticipantExecutionRecord, actual: ManagedParticipantState,
    initialMembers: readonly FamilyMember[]): boolean {
    const lineage = familyLineage(initialMembers)
    const initialClosed = new Set(initialMembers.filter(member => member.closed).map(member => member.threadId))
    const priorRetirement = execution.lastNativeState?.helper_retirement
    const priorPending = new Set(object(priorRetirement) && Array.isArray(priorRetirement.pending)
      ? priorRetirement.pending.filter(object).map(item => item.native_thread_id) : [])
    return initialMembers.some(member => {
      const helper = actual.internalHelpers!.find(value => value.threadId === member.threadId)
      if (member.closed) return !execution.nativeHelpers?.[member.threadId]?.closedNativeCustodies[member.custodyId]
        || helper?.commandCoverage === 'recovered_partial'
      return (helper?.control?.helperRetirementEligible !== false || priorPending.has(member.threadId))
        && !hasOpenDescendant(member.threadId, lineage, initialClosed) && helper?.activeTurnId === null && helper.latestTurn !== null
        && ['completed', 'failed', 'interrupted'].includes(helper.latestTurn.status)
    })
  }

  private async run(executionId: string): Promise<JsonObject> {
    const closed: string[] = [], pending: JsonObject[] = []
    const result = (): JsonObject => ({ status: pending.length ? 'pending' : 'ready', releaseBlocked: pending.length > 0,
      execution_id: executionId, closed, pending })
    const native = this.boundary(executionId)
    let execution = this.execution(executionId)
    if (!native || !execution.nativeThreadId || !execution.nativeCustodyId) return result()
    let actual = await native.readManagedParticipantState(execution.nativeThreadId)
    if (actual.control?.helpersCoverage === undefined) return result()
    const initialMembers = actual.control.helperMembers
    if (!initialMembers || !actual.internalHelpers || actual.control.custodyId !== execution.nativeCustodyId
        || actual.threadId !== execution.nativeThreadId || actual.executionId !== executionId) {
      pending.push({ reason: 'native_helper_retirement_census_unavailable' }); return result()
    }
    if (!this.hasCandidate(execution, actual, initialMembers)) return result()
    if (!native.retireManagedHelper || !native.readManagedHelperRetirement) {
      pending.push({ reason: 'native_helper_retirement_capability_unavailable' }); return result()
    }
    await native.holdManagedParticipant(execution.nativeThreadId)
    actual = await native.readManagedParticipantState(execution.nativeThreadId)
    const control = actual.control
    if (!control?.held || control.custodyId !== execution.nativeCustodyId || !control.helperMembers) {
      pending.push({ reason: 'native_helper_retirement_hold_unestablished' }); return result()
    }
    await this.state.reconcileNativeHelpers({ executionId, rootNativeThreadId: execution.nativeThreadId,
      rootCustodyId: execution.nativeCustodyId, members: control.helperMembers })
    execution = this.execution(executionId)
    const rootBinding = this.binding(execution)
    // Each effect retains its own durable request and exact completion. Publish
    // the family payload and index once for independent closures. Until that
    // succeeds, none is restored or counted as a settled descendant. A cold
    // retry joins the same original operations to the native receipts below.
    const batch: ParticipantClosedNativeCustody[] = []
    const publish = async (reason: string, retired?: Set<string>) => {
      if (!batch.length) return
      const proofs = batch.splice(0)
      try {
        await this.state.recordClosedNativeHelpers({ executionId, rootNativeThreadId: rootBinding.nativeThreadId,
          rootCustodyId: control.custodyId, closed: proofs })
      } catch {
        for (const proof of proofs) pending.push({ native_thread_id: proof.nativeThreadId, reason })
        return
      }
      for (const proof of proofs) {
        try {
          native.restoreClosedManagedCustody(proof.nativeThreadId, [proof])
          closed.push(proof.nativeThreadId)
          retired?.add(proof.nativeThreadId)
        } catch { pending.push({ native_thread_id: proof.nativeThreadId, reason }) }
      }
    }
    // First reconcile native-closed members. Their old command proof can be
    // partial after reconnect; the retained pre-effect basis supplies it.
    for (const member of control.helperMembers.filter(member => member.closed)) {
      const helper = execution.nativeHelpers![member.threadId]!
      const retained = helper.closedNativeCustodies[member.custodyId]
      if (retained) { native.restoreClosedManagedCustody(member.threadId, [retained]); continue }
      if (!member.retirementOperationId) { pending.push({ native_thread_id: member.threadId, reason: 'native_helper_retirement_original_missing' }); continue }
      const original = await this.original(member.retirementOperationId, rootBinding)
      if (!original) { pending.push({ native_thread_id: member.threadId, reason: 'native_helper_retirement_basis_missing' }); continue }
      try {
        const request = this.requestBasis(original, execution, helper)
        const receipt = await native.readManagedHelperRetirement(execution.nativeThreadId!, {
          helperThreadId: member.threadId, expectedCustodyId: member.custodyId, operationId: original.operationId })
        if (!this.matches(receipt, original.operationId, request)) throw new Error('Original helper retirement receipt unavailable')
        batch.push(await this.completeOriginal(execution, helper, original, receipt))
      } catch { pending.push({ native_thread_id: member.threadId, reason: 'native_helper_retirement_original_unresolved' }) }
    }
    await publish('native_helper_retirement_original_unresolved')
    if (pending.length) return result()
    const collection = await this.output.collect(executionId)
    if (collection.status !== 'ready') { pending.push({ reason: 'native_helper_retirement_output_pending' }); return result() }
    actual = await native.readManagedParticipantState(execution.nativeThreadId!)
    if (actual.pendingOwnerOperations !== 0 || actual.uncertainInputs.length !== 0
        || this.state.readMaterialCustodyFailures().some(failure => failure.execution_id === executionId)) {
      pending.push({ reason: 'native_helper_retirement_material_or_owner_pending' }); return result()
    }
    if (actual.freshness !== 'fresh' || !actual.control?.held || actual.control.familyAdmittedTools !== 0 || actual.control.familyActiveInference !== 0
        || actual.control.familyActiveOwnerOperations !== 0 || actual.threadId !== execution.nativeThreadId || actual.executionId !== executionId
        || actual.control.custodyId !== execution.nativeCustodyId || actual.control.helpersCoverage !== 'current_family_incarnation'
        || !actual.control.helperMembers || !actual.internalHelpers) {
      pending.push({ reason: 'native_helper_retirement_family_not_drained' }); return result()
    }
    // A held sibling can still have a turn waiting for inference. Its owner can
    // append original input here before any retirement closes a helper Session.
    await this.beforeHelperRetirement?.(actual)
    execution = this.execution(executionId)
    const finalMembers = actual.control.helperMembers
    const retiredMembers = new Set(finalMembers.filter(member => member.closed).map(member => member.threadId))
    const lineage = familyLineage(finalMembers)
    const depth = (helper: ManagedParticipantState) => lineage.get(helper.threadId)?.length ?? 0
    const helpers = [...actual.internalHelpers].sort((left, right) => depth(right) - depth(left))
    let level = 0
    for (const helperState of helpers) {
      // Preserve leaf-first custody. An ancestor can only retire after the
      // entire descendant path has been published and restored successfully.
      if (depth(helperState) !== level) {
        await publish('native_helper_retirement_outcome_unresolved', retiredMembers)
        level = depth(helperState)
      }
      if (helperState.internalHelperClosed || !this.settled(helperState)) continue
      if (hasOpenDescendant(helperState.threadId, lineage, retiredMembers)) continue
      const helper = execution.nativeHelpers?.[helperState.threadId]
      if (!helper || helper.nativeCustodyId !== helperState.control!.custodyId
          || Object.values(helper.nativeCodeModeCollections).some(head => !isCollectionSettled(head))) continue
      const legacyId = identity(executionId, helper)
      const priorCommands = new Set(Object.values(helper.closedNativeCustodies).flatMap(custody =>
        custody.commands.map(command => JSON.stringify([command.turnId, command.itemId]))))
      const request: RetirementRequest = { tool: 'host_native_helper_retirement', source: { execution_id: executionId,
        root_native_thread_id: execution.nativeThreadId!, root_custody_id: execution.nativeCustodyId!,
        native_thread_id: helper.nativeThreadId, parent_native_thread_id: helper.parentThreadId, custody_id: helper.nativeCustodyId },
      basis: { executionId, nativeThreadId: helper.nativeThreadId, custodyId: helper.nativeCustodyId,
        finalCommandSequence: helperState.control!.commandSequence, commands: helperState.commands
          .filter(command => !priorCommands.has(JSON.stringify([command.turnId, command.itemId]))).map(command => ({ ...command })) } }
      const basisId = createHash('sha256').update(JSON.stringify([legacyId, request.basis.finalCommandSequence])).digest('hex')
      try {
        let original = await this.original(basisId, rootBinding) ?? await this.original(legacyId, rootBinding)
        const args = (operationId: string) => ({ helperThreadId: helper.nativeThreadId, expectedCustodyId: helper.nativeCustodyId, operationId })
        let receipt
        if (original) {
          const saved = this.requestBasis(original, execution, helper)
          const observed = await native.readManagedHelperRetirement(execution.nativeThreadId!, args(original.operationId))
          if (!observed) throw new Error('Original helper retirement outcome unavailable')
          if ('unattempted' in observed) {
            if (original.state !== 'pending') throw new Error('Completed helper retirement has no native receipt')
            if (!isDeepStrictEqual(saved.basis, request.basis)) {
              if (original.operationId === basisId) throw new Error('Helper retirement command basis has changed at its original cut')
              original = null
            }
          } else {
            if (!this.matches(observed, original.operationId, saved)) throw new Error('Original helper retirement receipt differs')
            receipt = observed
          }
        }
        if (!receipt) {
          if (helperState.control!.helperRetirementEligible === false) continue
          original ??= await this.operations.begin(basisId, rootBinding, request)
          receipt = await native.retireManagedHelper(execution.nativeThreadId!, args(original.operationId))
        }
        if (!original) throw new Error('Native helper closure has no original operation')
        batch.push(await this.completeOriginal(execution, helper, original, receipt))
      } catch { pending.push({ native_thread_id: helper.nativeThreadId, reason: 'native_helper_retirement_outcome_unresolved' }) }
    }
    await publish('native_helper_retirement_outcome_unresolved', retiredMembers)
    return result()
  }
}

import assert from 'node:assert/strict'
import { createHash } from 'node:crypto'
import fs from 'node:fs'
import os from 'node:os'
import path from 'node:path'
import test from 'node:test'

import type {
  BoundedGoalEpochHandle,
  BoundedGoalEpochRequest,
  GoalEpochNativeMaterialObservation,
  GoalEpochNativeDelegationState,
  GoalEpochNativeMaterialObservationReceipt,
  GoalEpochState,
  GoalEpochStopContext,
  GoalEpochStopReason,
  GoalEpochStopResult,
} from '../../../packages/codex-thread-core/dist/index.js'

import {
  PINNED_COGNITIVE_POLICY_ID,
  PINNED_COGNITIVE_POLICY_SHA256,
  PINNED_MODEL,
  PINNED_MODEL_PROVIDER,
  PINNED_REASONING_EFFORT,
  PROVISIONAL_V1_PREDECESSOR_RELEASE_SHA,
  PROVISIONAL_V2_PREDECESSOR_RELEASE_SHA,
  PROVISIONAL_V3_PREDECESSOR_RELEASE_SHA,
  qualificationIdForRelease,
  type CompatiblePredecessorRelease,
  type MissionHostConfig,
} from './config.js'
import {
  MissionBridgeError,
  type ExecutiveEpochBinding,
  type GoalStopContext,
  type JsonObject,
  type MissionHostRole,
  type MissionOwnerBridge,
  type OpenExecutiveEpochInput,
  type SemanticOperationBinding,
} from './mission-bridge.js'
import {
  HOST_STATE_SCHEMA_VERSION,
  LEGACY_HOST_STATE_SCHEMA_VERSION,
  MissionHost,
  type CodexEpochBoundary,
  type CodexEpochBoundaryCallbacks,
  type CodexEpochBoundaryFactory,
  type EpochOperationalState,
  type MissionHostState,
  type MissionHostStateStore,
} from './mission-host.js'

function config(): MissionHostConfig {
  const root = fs.mkdtempSync(path.join(os.tmpdir(), 'rh-mission-host-'))
  const missionWorkspaceRoot = path.join(root, 'mission')
  fs.mkdirSync(missionWorkspaceRoot)
  return {
    repoRoot: '/release',
    releaseSha: 'a'.repeat(40),
    releaseRecordPath: '/release/.vector-mosaic-rh-mission-release.json',
    releaseRecord: {
      schemaVersion: 'wc.rh_mission_host_release.v1',
      releaseSha: 'a'.repeat(40),
      bundleSha256: 'b'.repeat(64),
      bundleSize: 1,
      nodeVersion: 'v24.0.0',
      pnpmVersion: '10.0.0',
      codexVersion: '0.144.1',
      servicePackage: '@workstation-control/rh-mission-host',
      entrypointSha256: 'c'.repeat(64),
      modelProjectionPath: '.vector-mosaic-rh-mission-model-projection.json',
      modelProjectionSha256: 'd'.repeat(64),
      missionSeedPath: 'systems/mathematical_research/contracts/rh_autonomous_mission_seed.v1.json',
      missionSeedSha256: 'f'.repeat(64),
      operationContractSha256: 'b'.repeat(64),
      runtimeContractPath:
        'systems/mathematical_research/contracts/rh_autonomous_mission_runtime.v1.json',
      runtimeContractSha256: 'e'.repeat(64),
    },
    serviceEntrypointPath: '/release/systems/workstation_control/services/rh-mission-host/dist/main.js',
    runtimeContractPath:
      '/release/systems/mathematical_research/contracts/rh_autonomous_mission_runtime.v1.json',
    runtimeContractSha256: 'e'.repeat(64),
    cognitivePolicyPath:
      '/release/systems/mathematical_research/contracts/rh_cognitive_execution_policy.v1.json',
    missionWorkspaceRoot,
    goalsRoot: path.join(root, 'goals'),
    runtimeDir: path.join(root, 'runtime'),
    statePath: path.join(root, 'runtime', 'mission-host-state.json'),
    lockPath: path.join(root, 'runtime', 'mission-host.lock.json'),
    pythonPath: '/usr/bin/python3',
    codexCliPath: '/usr/bin/codex',
    missionScriptPath: '/release/scripts/tools/rh_mission.py',
    missionModelProjectionPath: '/release/mission-model-projection.json',
    missionModelProjection: {
      schemaVersion: 'mathematical_research.mission_model_projection.v1',
      contractSchemaVersion: 'mathematical_research.mission_operation_contract.v1',
      contractSha256: 'b'.repeat(64),
      inputSchemaSha256: 'c'.repeat(64),
      allowedOperations: [
        'orient',
        'retrieve',
        'record_strategy',
        'record_context',
        'interpret_material',
        'checkpoint',
      ],
      inputSchema: { type: 'object' },
      resultSchemas: {
        orient: { type: 'object' },
        retrieve: { type: 'object' },
        record_strategy: { type: 'object' },
        record_context: { type: 'object' },
        interpret_material: { type: 'object' },
        checkpoint: { type: 'object' },
      },
    },
    projectId: 'project.rh',
    missionId: 'mission.rh',
    qualificationId: 'qualification.rh',
    objective: 'Advance one exact RH research frontier.',
    tokenBudget: 10_000,
    wallClockMs: 60_000,
    maxConcurrentSubagents: 2,
    maxCompletedEpochs: 2,
    pollIntervalMs: 1,
    bridgeTimeoutMs: 1_000,
    permissionProfileId: `rh-mission-linux-${'d'.repeat(32)}`,
    disabledMcpServerNames: [],
    syntheticDisabledMcpServerNames: [],
    expectedModelProvider: PINNED_MODEL_PROVIDER,
    expectedModel: PINNED_MODEL,
    reasoningEffort: PINNED_REASONING_EFFORT,
    cognitivePolicyId: PINNED_COGNITIVE_POLICY_ID,
    policyCanonicalSha256: PINNED_COGNITIVE_POLICY_SHA256,
  }
}

class MemoryStateStore implements MissionHostStateStore {
  readonly saves: MissionHostState[] = []

  constructor(
    public state: MissionHostState,
    private readonly events?: string[],
  ) {}

  async load(): Promise<MissionHostState> {
    return structuredClone(this.state)
  }

  async save(state: MissionHostState): Promise<void> {
    this.state = structuredClone(state)
    this.saves.push(structuredClone(state))
    this.events?.push(
      `state:save:${state.schemaVersion}:${state.releaseSha}:${state.activeEpoch?.threadId ?? 'none'}`,
    )
  }
}

function initialState(overrides: Partial<MissionHostState> = {}): MissionHostState {
  return {
    schemaVersion: HOST_STATE_SCHEMA_VERSION,
    releaseSha: 'a'.repeat(40),
    projectId: 'project.rh',
    missionId: 'mission.rh',
    qualificationId: 'qualification.rh',
    activeEpoch: null,
    continuity: null,
    completedEpochReceipts: [],
    releaseTransitions: [],
    updatedAt: '2026-08-18T00:00:00Z',
    ...overrides,
  }
}

const COMPATIBILITY_DIGEST = '4'.repeat(64)
const SECOND_COMPATIBILITY_DIGEST = '5'.repeat(64)
const THIRD_COMPATIBILITY_DIGEST = '6'.repeat(64)

function legacyState(overrides: Partial<MissionHostState> = {}): MissionHostState {
  const state = initialState({
    schemaVersion: LEGACY_HOST_STATE_SCHEMA_VERSION,
    releaseSha: PROVISIONAL_V1_PREDECESSOR_RELEASE_SHA,
    qualificationId: 'qualification.rh.persisted-d51',
    ...overrides,
  })
  delete state.releaseTransitions
  return state
}

function compatibleRelease(
  hostConfig: MissionHostConfig,
  predecessorReleaseSha: string,
): CompatiblePredecessorRelease {
  assert.ok(
    [
      PROVISIONAL_V1_PREDECESSOR_RELEASE_SHA,
      PROVISIONAL_V2_PREDECESSOR_RELEASE_SHA,
      PROVISIONAL_V3_PREDECESSOR_RELEASE_SHA,
    ].includes(predecessorReleaseSha),
  )
  return {
    fromReleaseSha: predecessorReleaseSha,
    toReleaseSha: hostConfig.releaseSha,
    compatibilityDigest:
      predecessorReleaseSha === PROVISIONAL_V1_PREDECESSOR_RELEASE_SHA
        ? COMPATIBILITY_DIGEST
        : predecessorReleaseSha === PROVISIONAL_V2_PREDECESSOR_RELEASE_SHA
          ? SECOND_COMPATIBILITY_DIGEST
          : THIRD_COMPATIBILITY_DIGEST,
  }
}

class FakeBridge implements MissionOwnerBridge {
  continuityPresent = false
  continuityHead: JsonObject | null = null
  currentCheckpoint: JsonObject | null = null
  readonly terminatedGoalContexts: GoalStopContext[] = []
  readonly failedEpochContexts: GoalStopContext[] = []
  private committedFailure: {
    reason: string
    executiveEpochId: string
    continuityIdentity: string
    recordHandleIdentity: string
    revision: number
  } | null = null

  constructor(
    private readonly events: string[],
    private readonly scenario: BoundaryScenario = 'valid',
  ) {}

  async reconstruct(role: MissionHostRole, phase?: 'predecessor_complete'): Promise<JsonObject> {
    this.events.push(`reconstruct:${role}:${phase ?? 'none'}`)
    if (this.committedFailure !== null) {
      const failure = this.committedFailure
      const reference = {
        digest_sha256: 'f'.repeat(64),
        head_role: 'current',
        identity: failure.continuityIdentity,
        kind: 'failed_executive_epoch',
        owner: 'executive_continuity',
        project_id: 'project.rh',
        revision: failure.revision,
        root_identity: 'a'.repeat(64),
      }
      return {
        continuity_head: reference,
        current_checkpoint: null,
        failed_epoch_interval: {
          reference,
          record_handle: `ctxh1/evidence/${encodeURIComponent(failure.recordHandleIdentity)}/${failure.revision}/${'f'.repeat(64)}`,
          document: {
            canonical_effect: 'none',
            committed_material_references: [],
            continuity_evidence_id: failure.continuityIdentity,
            continuity_revision: failure.revision,
            correction_eligible: true,
            executive_epoch_id: failure.executiveEpochId,
            executive_epoch_record_sha256: 'b'.repeat(64),
            failed_at: '2026-08-19T00:00:02Z',
            failure_reason: failure.reason,
            failure_stage: 'goal_runtime',
            interval_opened_at: '2026-08-19T00:00:01Z',
            kind: 'failed_executive_epoch',
            last_valid_checkpoint: null,
            mathematical_effect: 'none',
            mission_bundle_sha256: 'c'.repeat(64),
            mission_id: 'mission.rh',
            mission_revision: 1,
            project_id: 'project.rh',
            qualification_consequence: 'epoch_not_checkpointed',
            schema_version: 1,
            store_preconditions: {},
            terminal_scope: 'executive_epoch_local',
          },
        },
        strategy_effect: 'none',
        canonical_effect: 'none',
        mathematical_effect: 'none',
      }
    }
    return {
      continuity_head: this.continuityHead ?? (this.continuityPresent ? { kind: 'terminal' } : null),
      current_checkpoint: this.currentCheckpoint,
    }
  }

  async openExecutiveEpoch(input: OpenExecutiveEpochInput): Promise<JsonObject> {
    this.events.push(
      `open:${input.role}:${input.openingDisposition}:${input.predecessorCheckpointHandle ?? 'none'}`,
    )
    this.continuityPresent = true
    this.committedFailure = null
    this.continuityHead = {
      kind: 'executive_epoch',
      identity: `epoch.${input.rootThreadId}`,
      revision: 1,
    }
    return {
      executive_epoch_handle: `ctxh1/evidence/epoch.${input.rootThreadId}/1/${'e'.repeat(64)}`,
      executive_epoch_id: `epoch.${input.rootThreadId}`,
      opening_disposition: input.openingDisposition,
      replayed: false,
      canonical_effect: 'none',
    }
  }

  async executeSemanticOperation(request: unknown, binding: SemanticOperationBinding): Promise<JsonObject> {
    const operation = (request as { operation: string }).operation
    const input = (request as { input: Record<string, unknown> }).input
    this.events.push(`semantic:${binding.role}:${operation}`)
    this.continuityPresent = true
    if (operation === 'interpret_material') {
      const materialHandle = (input.captured_material_handles as string[])[0]
      return {
        schema_version: 'mathematical_research.mission_semantic_result.v1',
        operation,
        status: 'completed',
        result: {
          records: [
            {
              record_handle: `interpretation:${materialHandle}`,
              revision: 1,
              semantic_summary: 'bounded interpretation',
            },
          ],
          semantic_summary: 'bounded interpretation',
        },
        error: null,
      }
    }
    if (operation === 'record_strategy') {
      return {
        schema_version: 'mathematical_research.mission_semantic_result.v1',
        operation,
        status: 'completed',
        result: {
          record_handle: `strategy:${binding.rootThreadId}`,
          revision: 1,
          semantic_summary: 'causally grounded Strategy',
        },
        error: null,
      }
    }
    const disposition = String(input.disposition)
    const checkpointHandle = `ctxh1/evidence/checkpoint.${binding.rootThreadId}/2/${'c'.repeat(64)}`
    this.continuityHead = {
      kind: 'continuation_checkpoint',
      identity: `checkpoint.${binding.rootThreadId}`,
      revision: 2,
    }
    this.currentCheckpoint = {
      record_handle: checkpointHandle,
      reference: {
        kind: 'continuation_checkpoint',
        identity: `checkpoint.${binding.rootThreadId}`,
        revision: 2,
      },
      document: {
        kind: 'continuation_checkpoint',
        continuity_evidence_id: `checkpoint.${binding.rootThreadId}`,
        continuity_revision: 2,
        executive_epoch_id: `epoch.${binding.rootThreadId}`,
        terminal_fact: { disposition },
      },
    }
    return {
      schema_version: 'mathematical_research.mission_semantic_result.v1',
      operation,
      status: 'completed',
      result: {
        record_handle: checkpointHandle,
        revision: 1,
        semantic_summary: 'truthful',
      },
      error: null,
    }
  }

  async captureNativeMaterialObservation(
    observation: unknown,
    binding: ExecutiveEpochBinding,
  ): Promise<JsonObject> {
    this.events.push(`capture:${binding.role}:${(observation as { observationId: string }).observationId}`)
    return {
      material_handle: `material:${(observation as { observationId: string }).observationId}`,
      custody_status: 'store_cas_verified',
    }
  }

  async terminateGoal(context: GoalStopContext, binding: ExecutiveEpochBinding): Promise<JsonObject> {
    this.terminatedGoalContexts.push(structuredClone(context))
    this.events.push(`terminate:${binding.role}`)
    return { status: 'contained' }
  }

  async fenceMission(_context: GoalStopContext, binding: ExecutiveEpochBinding): Promise<JsonObject> {
    this.events.push(`fence:${binding.role}`)
    return { status: 'fenced' }
  }

  async recordFailedExecutiveEpoch(context: GoalStopContext, binding: ExecutiveEpochBinding): Promise<JsonObject> {
    this.failedEpochContexts.push(structuredClone(context))
    this.events.push(`failed:${binding.role}`)
    this.continuityPresent = true
    if (context.reason !== 'usageLimited') {
      return { failed_epoch_handle: `failed:${binding.rootThreadId}` }
    }
    const continuityIdentity = `epoch.${binding.rootThreadId}`
    this.committedFailure = {
      reason: context.reason,
      executiveEpochId: continuityIdentity,
      continuityIdentity,
      recordHandleIdentity: continuityIdentity,
      revision: 2,
    }
    return {
      failed_epoch_handle: `ctxh1/evidence/${encodeURIComponent(continuityIdentity)}/2/${'f'.repeat(64)}`,
    }
  }

  corruptCommittedFailureReason(reason: string): void {
    assert.ok(this.committedFailure)
    this.committedFailure.reason = reason
  }

  corruptCommittedFailureRecordIdentity(identity: string): void {
    assert.ok(this.committedFailure)
    this.committedFailure.recordHandleIdentity = identity
  }
}

type BoundaryScenario =
  | 'valid'
  | 'successor_adopt_then_stop'
  | 'successor_revise_then_stop'
  | 'predecessor_missing_output'
  | 'predecessor_unknown_marker'
  | 'predecessor_duplicate_role'
  | 'predecessor_misdepth'
  | 'predecessor_usage_limited'
  | 'predecessor_boundary_failure'
  | 'successor_nonzero_completion'

class FakeBoundary implements CodexEpochBoundary {
  private readonly completed = new Set<string>()
  private readonly delegations = new Map<string, readonly GoalEpochNativeDelegationState[]>()
  private readonly observations = new Map<string, readonly GoalEpochNativeMaterialObservationReceipt[]>()
  readonly writableRoots: readonly string[]

  constructor(
    private readonly events: string[],
    readonly workspaceRoot: string,
    private readonly callbacks: CodexEpochBoundaryCallbacks,
    private readonly epochIndex: number,
    private readonly requests: BoundedGoalEpochRequest[],
    private readonly scenario: BoundaryScenario,
  ) {
    this.writableRoots = [workspaceRoot]
  }

  async start(): Promise<void> {
    this.events.push(`boundary:start:${this.epochIndex}`)
  }

  async stop(): Promise<void> {
    this.events.push(`boundary:stop:${this.epochIndex}`)
  }

  async startBoundedGoalEpoch(request: BoundedGoalEpochRequest): Promise<BoundedGoalEpochHandle> {
    this.requests.push(structuredClone(request))
    const index = this.epochIndex
    const threadId = `thread.${index}`
    const turnId = `turn.${index}`
    this.events.push(`boundary:start-epoch:${index}`)
    await this.callbacks.onEpochIdentityMaterialized({
      threadId,
      workspaceRoot: this.workspaceRoot,
      sessionId: `session.${index}`,
      appServerPid: 100 + index,
    })
    return {
      threadId,
      turnId,
      goal: {
        threadId,
        objective: request.objective,
        status: 'active',
        tokenBudget: request.tokenBudget,
        tokensUsed: 0,
        timeUsedSeconds: 0,
        createdAt: 1,
        updatedAt: 1,
      },
      workspaceRoot: this.workspaceRoot,
      deadlineAt: '2026-08-19T00:00:00Z',
      instructionSources: [],
      limits: {
        tokenBudget: request.tokenBudget,
        wallClockMs: request.wallClockMs,
        maxConcurrentSubagents: request.maxConcurrentSubagents,
        networkAccess: false,
        writableRoots: [this.workspaceRoot],
        readOnlyRoots: ['/release'],
        dynamicTools: 1,
        environments: 0,
        selectedCapabilityRoots: 0,
        exposedMcpTools: 0,
        modelLocalFilesystemTools: 0,
        modelNetworkTools: 0,
        nativeSubagentsInheritNoEnvironment: true,
        nativeSubagentsInheritInstructionSources: true,
        toolSurfaceContract: 'no-environment-v1',
        permissionProfileId: request.permissionProfileId,
      },
    }
  }

  async readGoalEpochState(threadId: string): Promise<GoalEpochState> {
    if (!this.completed.has(threadId) && threadId === 'thread.0') {
      if (this.scenario === 'predecessor_boundary_failure') {
        throw new Error('injected ordinary boundary failure')
      }
      if (this.scenario === 'predecessor_usage_limited') {
        return {
          goal: {
            threadId,
            objective: 'objective',
            status: 'usageLimited',
            tokenBudget: 10_000,
            tokensUsed: 0,
            timeUsedSeconds: 0,
            createdAt: 1,
            updatedAt: 2,
          },
          threadStatus: 'idle',
          activeTurnId: null,
          descendants: [],
          nativeDelegations: [],
          nativeMaterialObservations: [],
          modelAttestation: null,
        }
      }
    }
    if (!this.completed.has(threadId)) {
      const index = Number(threadId.split('.')[1])
      const nativeDelegations: GoalEpochNativeDelegationState[] = []
      const nativeObservations: GoalEpochNativeMaterialObservationReceipt[] = []
      const successorChoice =
        index === 1 && this.scenario === 'successor_adopt_then_stop'
          ? 'adopt'
          : index === 1 && this.scenario === 'successor_revise_then_stop'
            ? 'revise'
            : 'stop'
      if (index > 0) {
        if (successorChoice !== 'stop') {
          const denied = await this.callbacks.onDynamicToolCall({
            threadId,
            turnId: `turn.${index}`,
            callId: `pre-authority.${index}`,
            tool: 'rh_mission',
            namespace: null,
            arguments: { operation: 'orient', input: { focus_question: null } },
            qualificationEventOrdinal: 5,
          })
          assert.equal(denied.success, false)
          this.events.push(`assert:pre-authority-denied:${successorChoice}`)
        }
        const disposition = await this.callbacks.onDynamicToolCall({
          threadId,
          turnId: `turn.${index}`,
          callId: `disposition.${index}`,
          tool: 'rh_successor_disposition',
          namespace: null,
          arguments: { disposition: successorChoice },
          qualificationEventOrdinal: 6,
        })
        assert.equal(disposition.success, true, disposition.contentItems[0]?.text)
        if (successorChoice !== 'stop') {
          const replayed = await this.callbacks.onDynamicToolCall({
            threadId,
            turnId: `turn.${index}`,
            callId: `disposition-replay.${index}`,
            tool: 'rh_successor_disposition',
            namespace: null,
            arguments: { disposition: successorChoice },
            qualificationEventOrdinal: 7,
          })
          assert.equal(replayed.success, true, replayed.contentItems[0]?.text)
          const changed = await this.callbacks.onDynamicToolCall({
            threadId,
            turnId: `turn.${index}`,
            callId: `disposition-change.${index}`,
            tool: 'rh_successor_disposition',
            namespace: null,
            arguments: { disposition: successorChoice === 'adopt' ? 'revise' : 'adopt' },
            qualificationEventOrdinal: 8,
          })
          assert.equal(changed.success, false)
          this.events.push(`assert:disposition-change-rejected:${successorChoice}`)
        }
      }
      const researchEpoch = index === 0 || successorChoice !== 'stop'
      if (researchEpoch) {
        const nativeOrdinalBase = index === 0 ? 0 : 10
        const roles = this.scenario === 'predecessor_duplicate_role'
          ? (['constructive', 'constructive'] as const)
          : (['constructive', 'hostile'] as const)
        for (const [roleIndex, role] of roles.entries()) {
          const childThreadId = `child.${index}.${roleIndex}`
          const assignmentId = `observation.${index}.${roleIndex}.assignment`
          const outputId = `observation.${index}.${roleIndex}.output`
          const assignment: GoalEpochNativeMaterialObservation = {
            observationId: assignmentId,
            materialKind: 'assignment',
            content:
              this.scenario === 'predecessor_unknown_marker' && roleIndex === 0
                ? 'Analyze constructively without a marker.'
                : `[RH_ROLE:${role}] Analyze the selected route independently.`,
            rootThreadId: threadId,
            parentThreadId: threadId,
            childThreadId,
            depth: this.scenario === 'predecessor_misdepth' && roleIndex === 0 ? 2 : 1,
            rootTurnId: `turn.${index}`,
            sourceThreadId: threadId,
            sourceTurnId: `turn.${index}`,
            sourceCallId: `spawn.${index}.${roleIndex}`,
            sourceTool: 'spawnAgent',
            observedAtEventOrdinal: nativeOrdinalBase + roleIndex * 2 + 1,
            completedAt: null,
            provider: 'openai',
            model: 'gpt-5.6-sol',
            reasoningEffort: 'ultra',
          }
          await this.callbacks.onNativeMaterialObserved(assignment)
          const { content: _assignmentContent, ...assignmentReceipt } = assignment
          nativeObservations.push({
            ...assignmentReceipt,
            contentSha256: createHash('sha256').update(assignment.content, 'utf8').digest('hex'),
            custodyStatus: 'delivered',
          })
          const omitOutput = this.scenario === 'predecessor_missing_output' && roleIndex === 1
          if (!omitOutput) {
            const output: GoalEpochNativeMaterialObservation = {
              ...assignment,
              observationId: outputId,
              materialKind: 'output',
              content: `exact ${role} worker output`,
              sourceThreadId: childThreadId,
              sourceTurnId: `child-turn.${index}.${roleIndex}`,
              sourceCallId: `wait.${index}.${roleIndex}`,
              sourceTool: 'wait',
              observedAtEventOrdinal: nativeOrdinalBase + roleIndex * 2 + 2,
              completedAt: '2026-08-18T00:00:00Z',
            }
            await this.callbacks.onNativeMaterialObserved(output)
            const { content: _outputContent, ...outputReceipt } = output
            nativeObservations.push({
              ...outputReceipt,
              contentSha256: createHash('sha256').update(output.content, 'utf8').digest('hex'),
              custodyStatus: 'delivered',
            })
          }
          nativeDelegations.push({
            childThreadId,
            parentThreadId: threadId,
            depth: 1,
            rootTurnId: `turn.${index}`,
            spawnCallId: `spawn.${index}.${roleIndex}`,
            spawnEventOrdinal: nativeOrdinalBase + roleIndex * 2 + 1,
            renderedAssignmentSha256: createHash('sha256').update(assignment.content, 'utf8').digest('hex'),
            outputSha256: omitOutput
              ? null
              : createHash('sha256').update(`exact ${role} worker output`, 'utf8').digest('hex'),
            completedAt: omitOutput ? null : '2026-08-18T00:00:00Z',
            completionEventOrdinal: omitOutput ? null : nativeOrdinalBase + roleIndex * 2 + 2,
            turnCount: omitOutput ? 0 : 1,
            terminalStatus: omitOutput ? null : 'completed',
            assignmentObservationIds: [assignmentId],
            outputObservationIds: omitOutput ? [] : [outputId],
            adaptiveInteractionCount: 0,
          })
        }
      } else if (this.scenario === 'successor_nonzero_completion') {
        nativeDelegations.push({
          childThreadId: `child.${index}.unexpected`,
          parentThreadId: threadId,
          depth: 1,
          rootTurnId: `turn.${index}`,
          spawnCallId: `spawn.${index}.unexpected`,
          spawnEventOrdinal: 1,
          renderedAssignmentSha256: 'a'.repeat(64),
          outputSha256: 'b'.repeat(64),
          completedAt: '2026-08-18T00:00:00Z',
          completionEventOrdinal: 2,
          turnCount: 1,
          terminalStatus: 'completed',
          assignmentObservationIds: ['unexpected.assignment'],
          outputObservationIds: ['unexpected.output'],
          adaptiveInteractionCount: 0,
        })
      }
      this.delegations.set(threadId, nativeDelegations)
      this.observations.set(threadId, nativeObservations)
      if (researchEpoch && this.scenario !== 'predecessor_missing_output') {
        const semanticOrdinalBase = index === 0 ? 10 : 20
        const interpretationHandles: string[] = []
        for (let roleIndex = 0; roleIndex < 2; roleIndex += 1) {
          const interpreted = await this.callbacks.onDynamicToolCall({
            threadId,
            turnId: `turn.${index}`,
            callId: `interpret.${roleIndex}`,
            tool: 'rh_mission',
            namespace: null,
            arguments: {
              operation: 'interpret_material',
              input: {
                captured_material_handles: [`material:observation.${index}.${roleIndex}.output`],
              },
            },
            qualificationEventOrdinal: semanticOrdinalBase + roleIndex,
          })
          assert.equal(interpreted.success, true, interpreted.contentItems[0]?.text)
          interpretationHandles.push(
            `interpretation:material:observation.${index}.${roleIndex}.output`,
          )
        }
        const strategy = await this.callbacks.onDynamicToolCall({
          threadId,
          turnId: `turn.${index}`,
          callId: `strategy.${index}`,
          tool: 'rh_mission',
          namespace: null,
          arguments: {
            operation: 'record_strategy',
            input: { evidence_basis: interpretationHandles },
          },
          qualificationEventOrdinal: semanticOrdinalBase + 2,
        })
        assert.equal(strategy.success, true, strategy.contentItems[0]?.text)
        const checkpoint = await this.callbacks.onDynamicToolCall({
          threadId,
          turnId: `turn.${index}`,
          callId: `checkpoint.${index}`,
          tool: 'rh_mission',
          namespace: null,
          arguments: {
            operation: 'checkpoint',
            input: {
              disposition: index === 0 ? 'continue' : successorChoice,
              strongest_evidence: interpretationHandles.map((handle) => ({ handle, why: 'independent result' })),
            },
          },
          qualificationEventOrdinal: semanticOrdinalBase + 3,
        })
        assert.equal(checkpoint.success, true, checkpoint.contentItems[0]?.text)
      }
      this.completed.add(threadId)
    }
    return {
      goal: {
        threadId,
        objective: 'objective',
        status: 'complete',
        tokenBudget: 10_000,
        tokensUsed: 1,
        timeUsedSeconds: 1,
        createdAt: 1,
        updatedAt: 2,
      },
      threadStatus: 'idle',
      activeTurnId: null,
      descendants: [],
      nativeDelegations: this.delegations.get(threadId) ?? [],
      nativeMaterialObservations: this.observations.get(threadId) ?? [],
      modelAttestation: {
        protocolContract: 'codex-app-server-0.144.1-rh-cognitive-execution-v1',
        cognitivePolicyId: PINNED_COGNITIVE_POLICY_ID,
        policyCanonicalSha256: PINNED_COGNITIVE_POLICY_SHA256,
        expected: {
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
        },
        rootThreadId: threadId,
        inventoryScope: 'root_and_recursive_descendants',
        inventorySnapshotKind: 'terminal_finalization',
        inventoryCompleteAtEventOrdinal: 20,
        discoveredDescendantCount: (this.delegations.get(threadId) ?? []).length,
        attestedDescendantCount: (this.delegations.get(threadId) ?? []).length,
        accountedThreadCount: (this.delegations.get(threadId) ?? []).length + 1,
        attestations: [],
      },
    }
  }

  async stopBoundedGoalEpoch(
    threadId: string,
    reason: GoalEpochStopReason,
    recovery?: Readonly<{
      phase: 'pending' | 'registered'
      expectedObjective: string
      expectedTokenBudget: number
    }>,
  ): Promise<GoalEpochStopResult> {
    this.events.push(`boundary:stop-epoch:${threadId}:${reason}`)
    await this.callbacks.onGoalTermination({
      threadId,
      turnId: null,
      reason,
      containmentScope: 'goal_local',
    } as GoalEpochStopContext)
    return {
      threadId,
      goal: null,
      interruptedTurnId: null,
      goalCleared: true,
      ...(recovery
        ? {
            recoveryDisposition: 'active_root_stopped_and_archived' as const,
            subtreeVerifiedAbsent: true,
          }
        : {}),
    }
  }

  async finalizeCompletedGoalEpoch(threadId: string): Promise<GoalEpochState> {
    this.events.push(`boundary:finalize:${threadId}`)
    return this.readGoalEpochState(threadId)
  }
}

class FakeBoundaryFactory implements CodexEpochBoundaryFactory {
  readonly boundaries: FakeBoundary[] = []
  readonly requests: BoundedGoalEpochRequest[] = []
  readonly emptyAtCreation: boolean[] = []
  startEpochCalls = 0

  constructor(
    private readonly events: string[],
    private readonly scenario: BoundaryScenario = 'valid',
  ) {}

  create(workspaceRoot: string, callbacks: CodexEpochBoundaryCallbacks): CodexEpochBoundary {
    const epochIndex = this.boundaries.length
    this.emptyAtCreation.push(fs.readdirSync(workspaceRoot).length === 0)
    const boundary = new FakeBoundary(
      this.events,
      workspaceRoot,
      callbacks,
      epochIndex,
      this.requests,
      this.scenario,
    )
    const startEpoch = boundary.startBoundedGoalEpoch.bind(boundary)
    boundary.startBoundedGoalEpoch = async (request) => {
      this.startEpochCalls += 1
      return startEpoch(request)
    }
    this.boundaries.push(boundary)
    return boundary
  }
}

function completedNativeFixture(threadId: string): {
  operational: EpochOperationalState
  delegations: GoalEpochNativeDelegationState[]
  observations: GoalEpochNativeMaterialObservationReceipt[]
} {
  const nativeChildren: EpochOperationalState['nativeChildren'] = []
  const delegations: GoalEpochNativeDelegationState[] = []
  const observations: GoalEpochNativeMaterialObservationReceipt[] = []
  for (const [index, role] of (['constructive', 'hostile'] as const).entries()) {
    const childThreadId = `child.crash.${index}`
    const assignmentId = `observation.crash.${index}.assignment`
    const outputId = `observation.crash.${index}.output`
    const assignmentContent = `[RH_ROLE:${role}] exact crash-recovery assignment`
    const outputContent = `exact crash-recovery ${role} output`
    const assignmentSha = createHash('sha256').update(assignmentContent, 'utf8').digest('hex')
    const outputSha = createHash('sha256').update(outputContent, 'utf8').digest('hex')
    nativeChildren.push({
      childThreadId,
      role,
      assignment: {
        observationId: assignmentId,
        contentSha256: assignmentSha,
        ownerCaptureHandle: `material:${assignmentId}`,
        eventOrdinal: index * 2 + 1,
      },
      output: {
        observationId: outputId,
        contentSha256: outputSha,
        ownerCaptureHandle: `material:${outputId}`,
        eventOrdinal: index * 2 + 2,
      },
      interpretationHandle: `interpretation:material:${outputId}`,
      interpretationEventOrdinal: 10 + index,
    })
    observations.push(
      {
        observationId: assignmentId,
        materialKind: 'assignment',
        contentSha256: assignmentSha,
        rootThreadId: threadId,
        parentThreadId: threadId,
        childThreadId,
        depth: 1,
        rootTurnId: 'turn.crash',
        sourceThreadId: threadId,
        sourceTurnId: 'turn.crash',
        sourceCallId: `spawn.crash.${index}`,
        sourceTool: 'spawnAgent',
        observedAtEventOrdinal: index * 2 + 1,
        completedAt: null,
        custodyStatus: 'delivered',
      },
      {
        observationId: outputId,
        materialKind: 'output',
        contentSha256: outputSha,
        rootThreadId: threadId,
        parentThreadId: threadId,
        childThreadId,
        depth: 1,
        rootTurnId: 'turn.crash',
        sourceThreadId: childThreadId,
        sourceTurnId: `child-turn.crash.${index}`,
        sourceCallId: `wait.crash.${index}`,
        sourceTool: 'wait',
        observedAtEventOrdinal: index * 2 + 2,
        completedAt: '2026-08-18T00:00:00Z',
        custodyStatus: 'delivered',
      },
    )
    delegations.push({
      childThreadId,
      parentThreadId: threadId,
      depth: 1,
      rootTurnId: 'turn.crash',
      spawnCallId: `spawn.crash.${index}`,
      spawnEventOrdinal: index * 2 + 1,
      renderedAssignmentSha256: assignmentSha,
      outputSha256: outputSha,
      completedAt: '2026-08-18T00:00:00Z',
      completionEventOrdinal: index * 2 + 2,
      turnCount: 1,
      terminalStatus: 'completed',
      assignmentObservationIds: [assignmentId],
      outputObservationIds: [outputId],
      adaptiveInteractionCount: 0,
    })
  }
  return {
    operational: {
      nativeChildren,
      strategyHandle: 'strategy:thread.crash',
      strategyEventOrdinal: 12,
      checkpointIntent: null,
      checkpointHandle: `ctxh1/evidence/checkpoint.thread.crash/2/${'c'.repeat(64)}`,
      checkpointDisposition: 'continue',
      checkpointEventOrdinal: 13,
    },
    delegations,
    observations,
  }
}

function failedActivePredecessor(hostConfig: MissionHostConfig): NonNullable<MissionHostState['activeEpoch']> {
  const workspaceRoot = path.join(hostConfig.goalsRoot, 'epoch-dead-v1')
  fs.mkdirSync(workspaceRoot, { recursive: true })
  return {
    role: 'predecessor',
    phase: 'registered',
    threadId: 'thread.dead-v1',
    rootTurnId: 'turn.dead-v1',
    sessionId: 'session.dead-v1',
    appServerPid: 999,
    objective: 'Advance one exact RH research frontier.',
    tokenBudget: 10_000,
    wallClockMs: 60_000,
    maxConcurrentSubagents: 2,
    workspaceRoot,
    predecessorCheckpointHandle: null,
    openingDisposition: 'initial',
    executiveEpochHandle: `ctxh1/evidence/epoch.thread.dead-v1/1/${'e'.repeat(64)}`,
    executiveEpochId: 'epoch.thread.dead-v1',
    operational: {
      nativeChildren: [],
      strategyHandle: null,
      strategyEventOrdinal: null,
      checkpointIntent: null,
      checkpointHandle: null,
      checkpointDisposition: null,
      checkpointEventOrdinal: null,
    },
  }
}

const FIRST_FAILED_HANDLE = 'failed:thread.dead-v1'
const C11_SUCCESSOR_THREAD_ID = 'thread.c11-successor'
const C11_SUCCESSOR_FAILED_HANDLE = `failed:${C11_SUCCESSOR_THREAD_ID}`

function activeC11RecoverySuccessor(
  hostConfig: MissionHostConfig,
): NonNullable<MissionHostState['activeEpoch']> {
  const workspaceRoot = path.join(hostConfig.goalsRoot, 'epoch-c11-successor')
  fs.mkdirSync(workspaceRoot, { recursive: true })
  return {
    role: 'fresh_successor',
    phase: 'registered',
    threadId: C11_SUCCESSOR_THREAD_ID,
    rootTurnId: 'turn.c11-successor',
    sessionId: C11_SUCCESSOR_THREAD_ID,
    appServerPid: 1001,
    objective: `${hostConfig.objective}\nFresh-successor duty: reconstruct the durable frontier and independently adopt, revise, or stop.`,
    tokenBudget: hostConfig.tokenBudget,
    wallClockMs: hostConfig.wallClockMs,
    maxConcurrentSubagents: hostConfig.maxConcurrentSubagents,
    workspaceRoot,
    predecessorCheckpointHandle: FIRST_FAILED_HANDLE,
    openingDisposition: 'adopt',
    executiveEpochHandle: `ctxh1/evidence/epoch.${C11_SUCCESSOR_THREAD_ID}/1/${'e'.repeat(64)}`,
    executiveEpochId: `epoch.${C11_SUCCESSOR_THREAD_ID}`,
    operational: {
      nativeChildren: [],
      strategyHandle: null,
      strategyEventOrdinal: null,
      checkpointIntent: null,
      checkpointHandle: null,
      checkpointDisposition: null,
      checkpointEventOrdinal: null,
    },
  }
}

function c11RecoveryState(
  hostConfig: MissionHostConfig,
  overrides: Partial<MissionHostState> = {},
): MissionHostState {
  return initialState({
    releaseSha: PROVISIONAL_V2_PREDECESSOR_RELEASE_SHA,
    qualificationId: 'qualification.rh.persisted-d51',
    continuity: {
      kind: 'failed_epoch',
      handle: FIRST_FAILED_HANDLE,
      disposition: null,
      epochThreadId: 'thread.dead-v1',
    },
    activeEpoch: activeC11RecoverySuccessor(hostConfig),
    completedEpochReceipts: [],
    releaseTransitions: [
      {
        fromReleaseSha: PROVISIONAL_V1_PREDECESSOR_RELEASE_SHA,
        toReleaseSha: PROVISIONAL_V2_PREDECESSOR_RELEASE_SHA,
        sourceActiveEpochThreadId: 'thread.dead-v1',
        reconciledContinuity: { kind: 'failed_epoch', handle: FIRST_FAILED_HANDLE },
        compatibilityDigest: COMPATIBILITY_DIGEST,
        transitionedAt: '2026-08-19T20:24:04.552Z',
      },
    ],
    ...overrides,
  })
}

const INCIDENT_CONTINUITY_IDENTITY = 'mission-continuity:mission.rh'
const INCIDENT_SOURCE_THREAD_ID = 'thread.2ce9-active'
const INCIDENT_CONTEXTUAL_THREAD_ID = 'thread.contextual-replacement'

function incidentContinuityHandle(
  revision: number,
  digestDigit: string,
  identity = INCIDENT_CONTINUITY_IDENTITY,
): string {
  return `ctxh1/evidence/${encodeURIComponent(identity)}/${revision}/${digestDigit.repeat(64)}`
}

const INCIDENT_REV2 = incidentContinuityHandle(2, '2')
const INCIDENT_REV4 = incidentContinuityHandle(4, '4')
const INCIDENT_REV5 = incidentContinuityHandle(5, '5')
const INCIDENT_REV6 = incidentContinuityHandle(6, '6')
const INCIDENT_REV7 = incidentContinuityHandle(7, '7')
const INCIDENT_REV8 = incidentContinuityHandle(8, '8')

function emptyOperationalState(): EpochOperationalState {
  return {
    nativeChildren: [],
    strategyHandle: null,
    strategyEventOrdinal: null,
    checkpointIntent: null,
    checkpointHandle: null,
    checkpointDisposition: null,
    checkpointEventOrdinal: null,
  }
}

function source2ce9Active(
  hostConfig: MissionHostConfig,
): NonNullable<MissionHostState['activeEpoch']> {
  const workspaceRoot = path.join(hostConfig.goalsRoot, 'epoch-2ce9-active')
  fs.mkdirSync(workspaceRoot, { recursive: true })
  return {
    role: 'fresh_successor',
    phase: 'registered',
    threadId: INCIDENT_SOURCE_THREAD_ID,
    rootTurnId: 'turn.2ce9-active',
    sessionId: INCIDENT_SOURCE_THREAD_ID,
    appServerPid: 2001,
    objective: `${hostConfig.objective}\nFresh-successor duty: reconstruct the durable frontier and independently adopt, revise, or stop.`,
    tokenBudget: hostConfig.tokenBudget,
    wallClockMs: hostConfig.wallClockMs,
    maxConcurrentSubagents: hostConfig.maxConcurrentSubagents,
    workspaceRoot,
    predecessorCheckpointHandle: INCIDENT_REV4,
    openingDisposition: 'adopt',
    executiveEpochHandle: INCIDENT_REV5,
    executiveEpochId: 'epoch.2ce9-active',
    operational: emptyOperationalState(),
  }
}

function source2ce9State(hostConfig: MissionHostConfig): MissionHostState {
  return {
    schemaVersion: HOST_STATE_SCHEMA_VERSION,
    releaseSha: PROVISIONAL_V3_PREDECESSOR_RELEASE_SHA,
    projectId: hostConfig.projectId,
    missionId: hostConfig.missionId,
    qualificationId: qualificationIdForRelease(
      hostConfig.missionId,
      PROVISIONAL_V1_PREDECESSOR_RELEASE_SHA,
    ),
    activeEpoch: source2ce9Active(hostConfig),
    continuity: {
      kind: 'failed_epoch',
      handle: INCIDENT_REV4,
      disposition: null,
      epochThreadId: 'thread.c11-active',
    },
    completedEpochReceipts: [],
    releaseTransitions: [
      {
        fromReleaseSha: PROVISIONAL_V1_PREDECESSOR_RELEASE_SHA,
        toReleaseSha: PROVISIONAL_V2_PREDECESSOR_RELEASE_SHA,
        sourceActiveEpochThreadId: 'thread.d51-active',
        reconciledContinuity: { kind: 'failed_epoch', handle: INCIDENT_REV2 },
        compatibilityDigest: COMPATIBILITY_DIGEST,
        transitionedAt: '2026-08-19T20:24:04.552Z',
      },
      {
        fromReleaseSha: PROVISIONAL_V2_PREDECESSOR_RELEASE_SHA,
        toReleaseSha: PROVISIONAL_V3_PREDECESSOR_RELEASE_SHA,
        sourceActiveEpochThreadId: 'thread.c11-active',
        reconciledContinuity: { kind: 'failed_epoch', handle: INCIDENT_REV4 },
        compatibilityDigest: SECOND_COMPATIBILITY_DIGEST,
        transitionedAt: '2026-08-19T21:11:12.964Z',
      },
    ],
    updatedAt: '2026-08-19T21:12:34.367Z',
  }
}

function adoptedIncidentState(
  hostConfig: MissionHostConfig,
  activeEpoch: MissionHostState['activeEpoch'] = null,
): MissionHostState {
  const source = source2ce9State(hostConfig)
  return {
    ...source,
    releaseSha: hostConfig.releaseSha,
    activeEpoch,
    continuity: {
      kind: 'failed_epoch',
      handle: INCIDENT_REV6,
      disposition: null,
      epochThreadId: INCIDENT_SOURCE_THREAD_ID,
    },
    releaseTransitions: [
      ...source.releaseTransitions!,
      {
        fromReleaseSha: PROVISIONAL_V3_PREDECESSOR_RELEASE_SHA,
        toReleaseSha: hostConfig.releaseSha,
        sourceActiveEpochThreadId: INCIDENT_SOURCE_THREAD_ID,
        reconciledContinuity: { kind: 'failed_epoch', handle: INCIDENT_REV6 },
        compatibilityDigest: THIRD_COMPATIBILITY_DIGEST,
        transitionedAt: '2026-08-19T22:00:00.000Z',
      },
    ],
    recoveryTerminalFailure: null,
  }
}

function contextualActive(
  hostConfig: MissionHostConfig,
): NonNullable<MissionHostState['activeEpoch']> {
  const workspaceRoot = path.join(hostConfig.goalsRoot, 'epoch-contextual-replacement')
  fs.mkdirSync(workspaceRoot, { recursive: true })
  return {
    role: 'fresh_successor',
    phase: 'registered',
    threadId: INCIDENT_CONTEXTUAL_THREAD_ID,
    rootTurnId: 'turn.contextual-replacement',
    sessionId: INCIDENT_CONTEXTUAL_THREAD_ID,
    appServerPid: 2002,
    objective: `${hostConfig.objective}\nFresh-successor duty: reconstruct the durable frontier and independently adopt, revise, or stop.`,
    tokenBudget: hostConfig.tokenBudget,
    wallClockMs: hostConfig.wallClockMs,
    maxConcurrentSubagents: hostConfig.maxConcurrentSubagents,
    workspaceRoot,
    predecessorCheckpointHandle: INCIDENT_REV6,
    openingDisposition: 'adopt',
    executiveEpochHandle: INCIDENT_REV7,
    executiveEpochId: `epoch.${INCIDENT_CONTEXTUAL_THREAD_ID}`,
    operational: emptyOperationalState(),
  }
}

class IncidentBridge implements MissionOwnerBridge {
  headKind: 'failed_executive_epoch' | 'executive_epoch' | 'continuation_checkpoint' =
    'failed_executive_epoch'
  headRevision = 6
  headDigestDigit = '9'
  headPayloadDigestDigit = '6'
  recordHandleIdentity = INCIDENT_CONTINUITY_IDENTITY
  recordHandleRevision = 6
  failedExecutiveEpochId = 'epoch.2ce9-active'
  failureReason: GoalEpochStopReason = 'dead_runner_recovery'
  committedMaterialReferences: unknown[] = []
  canonicalEffect = 'none'
  mathematicalEffect = 'none'
  strategyEffect = 'none'
  currentCheckpoint: JsonObject | null = null
  rejectOwnerOpen = false
  lostOwnerOpenResponses = 0

  constructor(
    private readonly hostConfig: MissionHostConfig,
    private readonly events: string[],
  ) {}

  setFailed(
    threadId: string,
    executiveEpochId: string,
    reason: GoalEpochStopReason,
    revision = 8,
  ): void {
    this.headKind = 'failed_executive_epoch'
    this.headRevision = revision
    this.headDigestDigit = String(revision)
    this.headPayloadDigestDigit = String(revision)
    this.recordHandleIdentity = INCIDENT_CONTINUITY_IDENTITY
    this.recordHandleRevision = revision
    this.failedExecutiveEpochId = executiveEpochId
    this.failureReason = reason
    this.currentCheckpoint = null
    this.events.push(`owner:set-failed:${threadId}:${reason}:${revision}`)
  }

  setOpen(): void {
    this.headKind = 'executive_epoch'
    this.headRevision = 7
    this.headDigestDigit = '7'
    this.currentCheckpoint = null
    this.events.push('owner:set-open:7')
  }

  private reference(): JsonObject {
    return {
      digest_sha256: this.headDigestDigit.repeat(64),
      head_role: 'current',
      identity: INCIDENT_CONTINUITY_IDENTITY,
      kind: this.headKind,
      owner: 'executive_continuity',
      project_id: this.hostConfig.projectId,
      revision: this.headRevision,
      root_identity: 'f'.repeat(64),
    }
  }

  private failedInterval(): JsonObject | null {
    if (this.headKind !== 'failed_executive_epoch') {
      return null
    }
    const reference = this.reference()
    return {
      reference,
      record_handle: incidentContinuityHandle(
        this.recordHandleRevision,
        this.headPayloadDigestDigit,
        this.recordHandleIdentity,
      ),
      document: {
        canonical_effect: this.canonicalEffect,
        committed_material_references: structuredClone(this.committedMaterialReferences),
        continuity_evidence_id: INCIDENT_CONTINUITY_IDENTITY,
        continuity_revision: this.headRevision,
        correction_eligible: true,
        executive_epoch_id: this.failedExecutiveEpochId,
        executive_epoch_record_sha256: 'a'.repeat(64),
        failed_at: '2026-08-19T21:14:51.205315Z',
        failure_reason: this.failureReason,
        failure_stage: 'goal_runtime',
        interval_opened_at: '2026-08-19T21:11:26.315281Z',
        kind: 'failed_executive_epoch',
        last_valid_checkpoint: null,
        mathematical_effect: this.mathematicalEffect,
        mission_bundle_sha256: 'b'.repeat(64),
        mission_id: this.hostConfig.missionId,
        mission_revision: 1,
        project_id: this.hostConfig.projectId,
        qualification_consequence: 'epoch_not_checkpointed',
        schema_version: 1,
        store_preconditions: {},
        terminal_scope: 'executive_epoch_local',
      },
    }
  }

  async reconstruct(role: MissionHostRole, phase?: 'predecessor_complete'): Promise<JsonObject> {
    this.events.push(`reconstruct:${role}:${phase ?? 'none'}:${this.headRevision}`)
    return {
      continuity_head: this.reference(),
      current_checkpoint: this.currentCheckpoint,
      failed_epoch_interval: this.failedInterval(),
      strategy_effect: this.strategyEffect,
      canonical_effect: this.canonicalEffect,
      mathematical_effect: this.mathematicalEffect,
    }
  }

  async openExecutiveEpoch(input: OpenExecutiveEpochInput): Promise<JsonObject> {
    this.events.push(
      `open:${input.role}:${input.openingDisposition}:${input.predecessorCheckpointHandle ?? 'none'}`,
    )
    if (this.rejectOwnerOpen) {
      throw new MissionBridgeError(
        'RH Mission owner rejected host action open_executive_epoch',
        1,
        [{ code: 'invalid_invocation', message: 'unretained owner detail' }],
      )
    }
    const replayed = this.headKind === 'executive_epoch' && this.headRevision === 7
    if (replayed) {
      this.events.push('owner:open-replay:7')
    }
    this.headKind = 'executive_epoch'
    this.headRevision = 7
    this.headDigestDigit = '7'
    this.currentCheckpoint = null
    if (this.lostOwnerOpenResponses > 0) {
      this.lostOwnerOpenResponses -= 1
      throw new MissionBridgeError('RH Mission bridge emitted no JSON result object', 1)
    }
    return {
      executive_epoch_handle: INCIDENT_REV7,
      executive_epoch_id: `epoch.${input.rootThreadId}`,
      opening_disposition: input.openingDisposition,
      replayed,
      canonical_effect: 'none',
    }
  }

  async executeSemanticOperation(request: unknown, binding: SemanticOperationBinding): Promise<JsonObject> {
    const operation = (request as { operation: string }).operation
    const input = (request as { input: Record<string, unknown> }).input
    this.events.push(`semantic:${binding.role}:${operation}`)
    if (operation === 'interpret_material') {
      const materialHandle = (input.captured_material_handles as string[])[0]
      return {
        schema_version: 'mathematical_research.mission_semantic_result.v1',
        operation,
        status: 'completed',
        result: {
          records: [
            {
              record_handle: `interpretation:${materialHandle}`,
              revision: 1,
              semantic_summary: 'bounded interpretation',
            },
          ],
          semantic_summary: 'bounded interpretation',
        },
        error: null,
      }
    }
    if (operation === 'record_strategy') {
      return {
        schema_version: 'mathematical_research.mission_semantic_result.v1',
        operation,
        status: 'completed',
        result: {
          record_handle: `strategy:${binding.rootThreadId}`,
          revision: 1,
          semantic_summary: 'causally grounded Strategy',
        },
        error: null,
      }
    }
    this.headKind = 'continuation_checkpoint'
    this.headRevision = 8
    this.headDigestDigit = '8'
    this.currentCheckpoint = {
      record_handle: INCIDENT_REV8,
      reference: { kind: 'continuation_checkpoint', identity: INCIDENT_CONTINUITY_IDENTITY, revision: 8 },
      document: {
        kind: 'continuation_checkpoint',
        continuity_evidence_id: INCIDENT_CONTINUITY_IDENTITY,
        continuity_revision: 8,
        executive_epoch_id: `epoch.${binding.rootThreadId}`,
        terminal_fact: { disposition: input.disposition },
      },
    }
    return {
      schema_version: 'mathematical_research.mission_semantic_result.v1',
      operation,
      status: 'completed',
      result: { record_handle: INCIDENT_REV8, revision: 1, semantic_summary: 'truthful' },
      error: null,
    }
  }

  async captureNativeMaterialObservation(
    observation: unknown,
    binding: ExecutiveEpochBinding,
  ): Promise<JsonObject> {
    this.events.push(`capture:${binding.role}:${(observation as { observationId: string }).observationId}`)
    return {
      material_handle: `material:${(observation as { observationId: string }).observationId}`,
      custody_status: 'store_cas_verified',
    }
  }

  async terminateGoal(_context: GoalStopContext, binding: ExecutiveEpochBinding): Promise<JsonObject> {
    this.events.push(`terminate:${binding.role}`)
    return { status: 'contained' }
  }

  async fenceMission(_context: GoalStopContext, binding: ExecutiveEpochBinding): Promise<JsonObject> {
    this.events.push(`fence:${binding.role}`)
    return { status: 'fenced' }
  }

  async recordFailedExecutiveEpoch(
    context: GoalStopContext,
    binding: ExecutiveEpochBinding,
  ): Promise<JsonObject> {
    this.events.push(`failed:${binding.role}`)
    this.setFailed(
      binding.rootThreadId,
      `epoch.${binding.rootThreadId}`,
      context.reason as GoalEpochStopReason,
      8,
    )
    return { failed_epoch_handle: INCIDENT_REV8 }
  }
}

type RecoveryDisposition = NonNullable<GoalEpochStopResult['recoveryDisposition']>

class IncidentRecoveryBoundary implements CodexEpochBoundary {
  constructor(
    private readonly events: string[],
    private readonly callbacks: CodexEpochBoundaryCallbacks,
    private readonly active: NonNullable<MissionHostState['activeEpoch']>,
    private readonly disposition: RecoveryDisposition,
  ) {}

  async start(): Promise<void> {
    this.events.push('boundary:incident-recovery-start')
  }

  async stop(): Promise<void> {
    this.events.push('boundary:incident-recovery-boundary-stop')
  }

  async startBoundedGoalEpoch(): Promise<BoundedGoalEpochHandle> {
    throw new Error('incident recovery must not start a Goal')
  }

  async readGoalEpochState(): Promise<GoalEpochState> {
    throw new Error('incident recovery must not read terminal Goal material')
  }

  async stopBoundedGoalEpoch(
    threadId: string,
    reason: GoalEpochStopReason,
  ): Promise<GoalEpochStopResult> {
    this.events.push(`boundary:incident-recovery-stop:${this.disposition}:${reason}`)
    await this.callbacks.onGoalTermination({
      threadId,
      turnId: this.active.rootTurnId,
      reason,
      containmentScope: 'goal_local',
    })
    return {
      threadId,
      goal: null,
      interruptedTurnId: this.active.rootTurnId,
      goalCleared: this.disposition === 'active_root_stopped_and_archived',
      recoveryDisposition: this.disposition,
      subtreeVerifiedAbsent: true,
    }
  }

  async finalizeCompletedGoalEpoch(): Promise<GoalEpochState> {
    throw new Error('incident recovery must not finalize a Goal')
  }
}

class ContextualFailureBoundary implements CodexEpochBoundary {
  private request: BoundedGoalEpochRequest | null = null

  constructor(
    private readonly events: string[],
    private readonly workspaceRoot: string,
    private readonly callbacks: CodexEpochBoundaryCallbacks,
  ) {}

  async start(): Promise<void> {
    this.events.push('boundary:contextual-failure-start')
  }

  async stop(): Promise<void> {
    this.events.push('boundary:contextual-failure-boundary-stop')
  }

  async startBoundedGoalEpoch(request: BoundedGoalEpochRequest): Promise<BoundedGoalEpochHandle> {
    this.request = request
    this.events.push('boundary:start-epoch:1')
    await this.callbacks.onEpochIdentityMaterialized({
      threadId: INCIDENT_CONTEXTUAL_THREAD_ID,
      workspaceRoot: this.workspaceRoot,
      sessionId: INCIDENT_CONTEXTUAL_THREAD_ID,
      appServerPid: 2002,
    })
    return {
      threadId: INCIDENT_CONTEXTUAL_THREAD_ID,
      turnId: 'turn.contextual-replacement',
      goal: {
        threadId: INCIDENT_CONTEXTUAL_THREAD_ID,
        objective: request.objective,
        status: 'active',
        tokenBudget: request.tokenBudget,
        tokensUsed: 0,
        timeUsedSeconds: 0,
        createdAt: 1,
        updatedAt: 1,
      },
      workspaceRoot: this.workspaceRoot,
      deadlineAt: '2026-08-19T23:00:00Z',
      instructionSources: [],
      limits: {
        tokenBudget: request.tokenBudget,
        wallClockMs: request.wallClockMs,
        maxConcurrentSubagents: request.maxConcurrentSubagents,
        networkAccess: false,
        writableRoots: [this.workspaceRoot],
        readOnlyRoots: ['/release'],
        dynamicTools: 2,
        environments: 0,
        selectedCapabilityRoots: 0,
        exposedMcpTools: 0,
        modelLocalFilesystemTools: 0,
        modelNetworkTools: 0,
        nativeSubagentsInheritNoEnvironment: true,
        nativeSubagentsInheritInstructionSources: true,
        toolSurfaceContract: 'no-environment-v1',
        permissionProfileId: request.permissionProfileId,
      },
    }
  }

  async readGoalEpochState(): Promise<GoalEpochState> {
    assert.ok(this.request)
    const disposition = await this.callbacks.onDynamicToolCall({
      threadId: INCIDENT_CONTEXTUAL_THREAD_ID,
      turnId: 'turn.contextual-replacement',
      callId: 'disposition.contextual',
      tool: 'rh_successor_disposition',
      namespace: null,
      arguments: { disposition: 'adopt' },
      qualificationEventOrdinal: 1,
    })
    assert.equal(disposition.success, true)
    throw new Error('injected contextual replacement failure')
  }

  async stopBoundedGoalEpoch(
    threadId: string,
    reason: GoalEpochStopReason,
  ): Promise<GoalEpochStopResult> {
    this.events.push(`boundary:contextual-failure-stop:${reason}`)
    await this.callbacks.onGoalTermination({
      threadId,
      turnId: 'turn.contextual-replacement',
      reason,
      containmentScope: 'goal_local',
    })
    return { threadId, goal: null, interruptedTurnId: null, goalCleared: true }
  }

  async finalizeCompletedGoalEpoch(): Promise<GoalEpochState> {
    throw new Error('failed contextual replacement must not finalize')
  }
}

class ContextualOwnerOpenFailureBoundary implements CodexEpochBoundary {
  private request: BoundedGoalEpochRequest | null = null
  readCalls = 0
  stopCalls = 0
  diagnostic: JsonObject | null = null

  constructor(
    private readonly events: string[],
    private readonly workspaceRoot: string,
    private readonly callbacks: CodexEpochBoundaryCallbacks,
  ) {}

  async start(): Promise<void> {
    this.events.push('boundary:contextual-owner-open-start')
  }

  async stop(): Promise<void> {
    this.events.push('boundary:contextual-owner-open-boundary-stop')
  }

  async startBoundedGoalEpoch(request: BoundedGoalEpochRequest): Promise<BoundedGoalEpochHandle> {
    this.request = request
    this.events.push('boundary:start-epoch:1')
    await this.callbacks.onEpochIdentityMaterialized({
      threadId: INCIDENT_CONTEXTUAL_THREAD_ID,
      workspaceRoot: this.workspaceRoot,
      sessionId: INCIDENT_CONTEXTUAL_THREAD_ID,
      appServerPid: 2002,
    })
    return {
      threadId: INCIDENT_CONTEXTUAL_THREAD_ID,
      turnId: 'turn.contextual-replacement',
      goal: {
        threadId: INCIDENT_CONTEXTUAL_THREAD_ID,
        objective: request.objective,
        status: 'active',
        tokenBudget: request.tokenBudget,
        tokensUsed: 0,
        timeUsedSeconds: 0,
        createdAt: 1,
        updatedAt: 1,
      },
      workspaceRoot: this.workspaceRoot,
      deadlineAt: '2026-08-19T23:00:00Z',
      instructionSources: [],
      limits: {
        tokenBudget: request.tokenBudget,
        wallClockMs: request.wallClockMs,
        maxConcurrentSubagents: request.maxConcurrentSubagents,
        networkAccess: false,
        writableRoots: [this.workspaceRoot],
        readOnlyRoots: ['/release'],
        dynamicTools: 2,
        environments: 0,
        selectedCapabilityRoots: 0,
        exposedMcpTools: 0,
        modelLocalFilesystemTools: 0,
        modelNetworkTools: 0,
        nativeSubagentsInheritNoEnvironment: true,
        nativeSubagentsInheritInstructionSources: true,
        toolSurfaceContract: 'no-environment-v1',
        permissionProfileId: request.permissionProfileId,
      },
    }
  }

  async readGoalEpochState(): Promise<GoalEpochState> {
    assert.ok(this.request)
    this.readCalls += 1
    assert.equal(this.readCalls, 1, 'owner-open failure must not continue the Goal')
    const disposition = await this.callbacks.onDynamicToolCall({
      threadId: INCIDENT_CONTEXTUAL_THREAD_ID,
      turnId: 'turn.contextual-replacement',
      callId: 'disposition.contextual',
      tool: 'rh_successor_disposition',
      namespace: null,
      arguments: { disposition: 'adopt' },
      qualificationEventOrdinal: 1,
    })
    assert.equal(disposition.success, false)
    const content = disposition.contentItems[0]
    assert.equal(content?.type, 'inputText')
    this.diagnostic = JSON.parse(content?.text ?? '') as JsonObject
    return {
      goal: null,
      threadStatus: 'idle',
      activeTurnId: null,
      descendants: [],
      nativeDelegations: [],
      nativeMaterialObservations: [],
      modelAttestation: null,
    }
  }

  async stopBoundedGoalEpoch(
    threadId: string,
    reason: GoalEpochStopReason,
  ): Promise<GoalEpochStopResult> {
    this.stopCalls += 1
    this.events.push(`boundary:contextual-owner-open-stop:${reason}`)
    await this.callbacks.onGoalTermination({
      threadId,
      turnId: 'turn.contextual-replacement',
      reason,
      containmentScope: 'goal_local',
    })
    return { threadId, goal: null, interruptedTurnId: 'turn.contextual-replacement', goalCleared: true }
  }

  async finalizeCompletedGoalEpoch(): Promise<GoalEpochState> {
    throw new Error('owner-open rejection must not finalize')
  }
}

class IncidentBoundaryFactory implements CodexEpochBoundaryFactory {
  readonly requests: BoundedGoalEpochRequest[] = []
  creates = 0
  ownerOpenFailureBoundary: ContextualOwnerOpenFailureBoundary | null = null

  constructor(
    private readonly events: string[],
    private readonly sourceActive: NonNullable<MissionHostState['activeEpoch']>,
    private readonly recoveryDisposition: RecoveryDisposition = 'active_root_stopped_and_archived',
    private readonly finalMode: 'stop' | 'checkpoint' | 'fail' | 'owner_open_reject' = 'stop',
  ) {}

  create(workspaceRoot: string, callbacks: CodexEpochBoundaryCallbacks): CodexEpochBoundary {
    const index = this.creates++
    if (index === 0) {
      return new IncidentRecoveryBoundary(
        this.events,
        callbacks,
        this.sourceActive,
        this.recoveryDisposition,
      )
    }
    if (this.finalMode === 'fail') {
      return new ContextualFailureBoundary(this.events, workspaceRoot, callbacks)
    }
    if (this.finalMode === 'owner_open_reject') {
      this.ownerOpenFailureBoundary = new ContextualOwnerOpenFailureBoundary(
        this.events,
        workspaceRoot,
        callbacks,
      )
      return this.ownerOpenFailureBoundary
    }
    return new FakeBoundary(
      this.events,
      workspaceRoot,
      callbacks,
      1,
      this.requests,
      this.finalMode === 'checkpoint' ? 'successor_adopt_then_stop' : 'valid',
    )
  }
}

class FailOnceAdoptionStore extends MemoryStateStore {
  private failed = false

  constructor(
    state: MissionHostState,
    private readonly targetReleaseSha: string,
  ) {
    super(state)
  }

  override async save(state: MissionHostState): Promise<void> {
    if (!this.failed && state.releaseSha === this.targetReleaseSha && state.releaseTransitions?.length === 3) {
      this.failed = true
      throw new Error('injected one-shot adoption save failure')
    }
    await super.save(state)
  }
}

class FailOnceOwnerOpenStore extends MemoryStateStore {
  private failed = false

  override async save(state: MissionHostState): Promise<void> {
    if (
      !this.failed &&
      state.activeEpoch?.openingDisposition === 'adopt' &&
      state.activeEpoch.executiveEpochHandle === INCIDENT_REV7
    ) {
      this.failed = true
      throw new Error('injected owner-open Host save failure')
    }
    await super.save(state)
  }
}

class FailOnceTerminalContainmentStore extends MemoryStateStore {
  private failed = false

  override async save(state: MissionHostState): Promise<void> {
    if (!this.failed && state.activeEpoch === null && state.recoveryTerminalFailure !== null) {
      this.failed = true
      throw new Error('injected terminal containment save failure')
    }
    await super.save(state)
  }
}

class FailOnceUsageLimitedContainmentStore extends MemoryStateStore {
  private failed = false

  override async save(state: MissionHostState): Promise<void> {
    if (
      !this.failed &&
      state.activeEpoch === null &&
      state.continuity?.kind === 'failed_epoch' &&
      state.continuity.epochThreadId === 'thread.0'
    ) {
      this.failed = true
      throw new Error('injected post-owner usage-limited Host save failure')
    }
    await super.save(state)
  }
}

class CheckpointRecoveryBoundary implements CodexEpochBoundary {
  private stopped = false

  constructor(
    private readonly events: string[],
    private readonly callbacks: CodexEpochBoundaryCallbacks,
    private readonly fixture: ReturnType<typeof completedNativeFixture>,
  ) {}

  async start(): Promise<void> {
    this.events.push('boundary:recovery-start')
  }

  async stop(): Promise<void> {
    this.events.push('boundary:recovery-boundary-stop')
  }

  async startBoundedGoalEpoch(): Promise<BoundedGoalEpochHandle> {
    throw new Error('recovery boundary must not start a fresh Goal')
  }

  async readGoalEpochState(threadId: string): Promise<GoalEpochState> {
    return {
      goal: this.stopped
        ? null
        : {
            threadId,
            objective: 'Advance one exact RH research frontier.',
            status: 'active',
            tokenBudget: 10_000,
            tokensUsed: 1,
            timeUsedSeconds: 1,
            createdAt: 1,
            updatedAt: 2,
          },
      threadStatus: this.stopped ? 'idle' : 'active',
      activeTurnId: this.stopped ? null : 'turn.crash',
      descendants: [],
      nativeDelegations: this.fixture.delegations,
      nativeMaterialObservations: this.fixture.observations,
      modelAttestation: {
        protocolContract: 'codex-app-server-0.144.1-rh-cognitive-execution-v1',
        cognitivePolicyId: PINNED_COGNITIVE_POLICY_ID,
        policyCanonicalSha256: PINNED_COGNITIVE_POLICY_SHA256,
        expected: {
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
        },
        rootThreadId: threadId,
        inventoryScope: 'root_and_recursive_descendants',
        inventorySnapshotKind: 'active_observation',
        inventoryCompleteAtEventOrdinal: 20,
        discoveredDescendantCount: 2,
        attestedDescendantCount: 2,
        accountedThreadCount: 3,
        attestations: [],
      },
    }
  }

  async stopBoundedGoalEpoch(threadId: string, reason: GoalEpochStopReason): Promise<GoalEpochStopResult> {
    this.events.push(`boundary:recovery-stop:${reason}`)
    await this.callbacks.onGoalTermination({
      threadId,
      turnId: 'turn.crash',
      reason,
      containmentScope: 'goal_local',
    })
    this.stopped = true
    return { threadId, goal: null, interruptedTurnId: 'turn.crash', goalCleared: true }
  }

  async finalizeCompletedGoalEpoch(): Promise<GoalEpochState> {
    throw new Error('dead-runner conservation uses the recovery stop boundary')
  }
}

class RecoveryThenSuccessorFactory implements CodexEpochBoundaryFactory {
  private count = 0
  readonly requests: BoundedGoalEpochRequest[] = []

  constructor(
    private readonly events: string[],
    private readonly fixture: ReturnType<typeof completedNativeFixture>,
    private readonly scenario: BoundaryScenario = 'valid',
  ) {}

  create(workspaceRoot: string, callbacks: CodexEpochBoundaryCallbacks): CodexEpochBoundary {
    const index = this.count++
    return index === 0
      ? new CheckpointRecoveryBoundary(this.events, callbacks, this.fixture)
      : new FakeBoundary(this.events, workspaceRoot, callbacks, index, this.requests, this.scenario)
  }
}

class FailingRecoveryFactory implements CodexEpochBoundaryFactory {
  startEpochCalls = 0

  constructor(private readonly events: string[]) {}

  create(): CodexEpochBoundary {
    return {
      start: async () => {
        this.events.push('boundary:failing-recovery-start')
      },
      stop: async () => {
        this.events.push('boundary:failing-recovery-stop')
      },
      startBoundedGoalEpoch: async () => {
        this.startEpochCalls += 1
        throw new Error('fresh Goal must not start during failed reconciliation')
      },
      readGoalEpochState: async () => {
        throw new Error('failed reconciliation must not read terminal Goal state')
      },
      stopBoundedGoalEpoch: async () => {
        this.events.push('boundary:failing-dead-runner-stop')
        throw new Error('injected dead-runner reconciliation failure')
      },
      finalizeCompletedGoalEpoch: async () => {
        throw new Error('failed reconciliation must not finalize')
      },
    }
  }
}

class AdoptionFailStateStore extends MemoryStateStore {
  constructor(
    state: MissionHostState,
    private readonly rejectedReleaseSha: string,
  ) {
    super(state)
  }

  override async save(state: MissionHostState): Promise<void> {
    if (state.releaseSha === this.rejectedReleaseSha) {
      throw new Error('injected atomic adoption failure')
    }
    await super.save(state)
  }
}

test('Host preserves native material, finalizes, reconstructs, and lets the fresh successor stop', async () => {
  const events: string[] = []
  const bridge = new FakeBridge(events)
  const hostConfig = config()
  const boundaryFactory = new FakeBoundaryFactory(events)
  const store = new MemoryStateStore(initialState())
  const host = new MissionHost(hostConfig, bridge, boundaryFactory, store, async () => undefined)

  const result = await host.run()

  assert.deepEqual(result, {
    status: 'stopped_by_successor',
    completedEpochs: 2,
    finalContinuity: {
      kind: 'executive_epoch',
      handle: `ctxh1/evidence/epoch.thread.1/1/${'e'.repeat(64)}`,
      disposition: 'stop',
      epochThreadId: 'thread.1',
    },
  })
  assert.ok(
    events.indexOf('capture:predecessor:observation.0.0.assignment') <
      events.indexOf('semantic:predecessor:checkpoint'),
  )
  assert.ok(events.indexOf('boundary:finalize:thread.0') < events.indexOf('boundary:stop:0'))
  assert.ok(events.indexOf('boundary:stop:0') < events.indexOf('reconstruct:predecessor:predecessor_complete'))
  assert.ok(events.indexOf('reconstruct:predecessor:predecessor_complete') < events.indexOf('boundary:start:1'))
  assert.ok(
    events.indexOf('reconstruct:predecessor:predecessor_complete') <
      events.indexOf(`open:fresh_successor:stop:ctxh1/evidence/checkpoint.thread.0/2/${'c'.repeat(64)}`),
  )
  assert.equal(events.some((event) => event.startsWith('semantic:fresh_successor:')), false)
  assert.match(
    boundaryFactory.requests[0]?.developerInstructions ?? '',
    /exactly two independent direct native children and no others/,
  )
  assert.match(boundaryFactory.requests[0]?.developerInstructions ?? '', /\[RH_ROLE:constructive\]/)
  assert.match(boundaryFactory.requests[0]?.developerInstructions ?? '', /\[RH_ROLE:hostile\]/)
  assert.match(
    boundaryFactory.requests[1]?.developerInstructions ?? '',
    /independent adopt, revise, or stop choice/,
  )
  assert.equal(boundaryFactory.boundaries.length, 2)
  assert.equal(store.state.completedEpochReceipts.length, 2)
  assert.deepEqual(
    store.saves.find((saved) => saved.activeEpoch?.operational.checkpointIntent?.callId === 'checkpoint.0')
      ?.activeEpoch?.operational.checkpointIntent,
    { callId: 'checkpoint.0', disposition: 'continue', eventOrdinal: 13 },
  )
  assert.notEqual(boundaryFactory.boundaries[0], boundaryFactory.boundaries[1])
  assert.deepEqual(boundaryFactory.emptyAtCreation, [true, true])
  assert.equal(fs.statSync(path.join(hostConfig.goalsRoot, 'temp')).isDirectory(), true)
  assert.notEqual(boundaryFactory.boundaries[0]?.workspaceRoot, boundaryFactory.boundaries[1]?.workspaceRoot)
  for (const boundary of boundaryFactory.boundaries) {
    assert.equal(path.dirname(boundary.workspaceRoot), hostConfig.goalsRoot)
    assert.notEqual(boundary.workspaceRoot, hostConfig.missionWorkspaceRoot)
    assert.equal(boundary.writableRoots.includes(hostConfig.missionWorkspaceRoot), false)
  }
})

test('usageLimited returns an exit-zero resource halt without an automatic successor and permits explicit restart', async () => {
  const events: string[] = []
  const bridge = new FakeBridge(events)
  const boundaryFactory = new FakeBoundaryFactory(events, 'predecessor_usage_limited')
  const store = new MemoryStateStore(initialState())
  const host = new MissionHost(config(), bridge, boundaryFactory, store, async () => undefined)

  const result = await host.run()

  assert.deepEqual(result, {
    status: 'usage_limited',
    completedEpochs: 0,
    finalContinuity: {
      kind: 'failed_epoch',
      handle: `ctxh1/evidence/epoch.thread.0/2/${'f'.repeat(64)}`,
      disposition: null,
      epochThreadId: 'thread.0',
    },
  })
  assert.equal(boundaryFactory.startEpochCalls, 1)
  assert.equal(boundaryFactory.boundaries.length, 1)
  assert.equal(events.filter((event) => event === 'boundary:stop-epoch:thread.0:boundary_failure').length, 1)
  assert.equal(events.filter((event) => event === 'terminate:predecessor').length, 1)
  assert.equal(events.filter((event) => event === 'failed:predecessor').length, 1)
  assert.deepEqual(bridge.terminatedGoalContexts.map((context) => context.reason), ['boundary_failure'])
  assert.deepEqual(bridge.failedEpochContexts.map((context) => context.reason), ['usageLimited'])
  assert.equal(store.state.activeEpoch, null)
  assert.equal(store.state.completedEpochReceipts.length, 0)

  const explicitRestart = await host.run()
  assert.equal(explicitRestart.status, 'stopped_by_successor')
  assert.equal(explicitRestart.completedEpochs, 1)
  assert.equal(boundaryFactory.startEpochCalls, 2)
  assert.equal(store.state.completedEpochReceipts.length, 1)
})

async function usageLimitedPostOwnerCommitCrash(): Promise<{
  events: string[]
  hostConfig: MissionHostConfig
  bridge: FakeBridge
  store: FailOnceUsageLimitedContainmentStore
}> {
  const events: string[] = []
  const hostConfig = config()
  const bridge = new FakeBridge(events)
  const store = new FailOnceUsageLimitedContainmentStore(initialState(), events)
  const boundaryFactory = new FakeBoundaryFactory(events, 'predecessor_usage_limited')

  await assert.rejects(
    new MissionHost(hostConfig, bridge, boundaryFactory, store, async () => undefined).run(),
    /injected post-owner usage-limited Host save failure/,
  )

  assert.equal(boundaryFactory.startEpochCalls, 1)
  assert.equal(store.state.activeEpoch?.threadId, 'thread.0')
  assert.equal(store.state.activeEpoch?.executiveEpochHandle, `ctxh1/evidence/epoch.thread.0/1/${'e'.repeat(64)}`)
  assert.equal(store.state.continuity, null)
  assert.equal(store.state.completedEpochReceipts.length, 0)
  assert.equal(events.filter((event) => event === 'terminate:predecessor').length, 1)
  assert.equal(events.filter((event) => event === 'failed:predecessor').length, 1)

  return { events, hostConfig, bridge, store }
}

test('restart adopts an owner-committed usageLimited interval without duplicate owner mutation or Goal allocation', async () => {
  const { events, hostConfig, bridge, store } = await usageLimitedPostOwnerCommitCrash()
  const recoveryFactory = new FakeBoundaryFactory(events, 'predecessor_usage_limited')

  const result = await new MissionHost(
    hostConfig,
    bridge,
    recoveryFactory,
    store,
    async () => undefined,
  ).run()

  assert.deepEqual(result, {
    status: 'usage_limited',
    completedEpochs: 0,
    finalContinuity: {
      kind: 'failed_epoch',
      handle: `ctxh1/evidence/epoch.thread.0/2/${'f'.repeat(64)}`,
      disposition: null,
      epochThreadId: 'thread.0',
    },
  })
  assert.equal(recoveryFactory.startEpochCalls, 0)
  assert.equal(recoveryFactory.boundaries.length, 1)
  assert.equal(events.filter((event) => event === 'terminate:predecessor').length, 1)
  assert.equal(events.filter((event) => event === 'failed:predecessor').length, 1)
  assert.equal(
    events.filter((event) => event === 'boundary:stop-epoch:thread.0:dead_runner_recovery').length,
    1,
  )
  assert.equal(store.state.activeEpoch, null)
  assert.equal(store.state.continuity?.handle, `ctxh1/evidence/epoch.thread.0/2/${'f'.repeat(64)}`)
  assert.equal(store.state.completedEpochReceipts.length, 0)
})

for (const invalidOwnerFailure of [
  {
    name: 'wrong reason',
    corrupt: (bridge: FakeBridge) => bridge.corruptCommittedFailureReason('boundary_failure'),
    error: /non-usage-limited failure outside contextual recovery/,
  },
  {
    name: 'wrong identity',
    corrupt: (bridge: FakeBridge) => bridge.corruptCommittedFailureRecordIdentity('epoch.wrong'),
    error: /failed continuity differs from the persisted active Executive Epoch/,
  },
] as const) {
  test(`restart rejects owner-committed usageLimited recovery with ${invalidOwnerFailure.name}`, async () => {
    const { events, hostConfig, bridge, store } = await usageLimitedPostOwnerCommitCrash()
    invalidOwnerFailure.corrupt(bridge)
    const recoveryFactory = new FakeBoundaryFactory(events, 'predecessor_usage_limited')

    await assert.rejects(
      new MissionHost(hostConfig, bridge, recoveryFactory, store, async () => undefined).run(),
      invalidOwnerFailure.error,
    )

    assert.equal(recoveryFactory.startEpochCalls, 0)
    assert.equal(recoveryFactory.boundaries.length, 0)
    assert.equal(events.filter((event) => event === 'terminate:predecessor').length, 1)
    assert.equal(events.filter((event) => event === 'failed:predecessor').length, 1)
    assert.equal(store.state.activeEpoch?.threadId, 'thread.0')
    assert.equal(store.state.continuity, null)
    assert.equal(store.state.completedEpochReceipts.length, 0)
  })
}

test('ordinary boundary failure remains a rejected run that the process reports with exit one', async () => {
  const events: string[] = []
  const bridge = new FakeBridge(events)
  const boundaryFactory = new FakeBoundaryFactory(events, 'predecessor_boundary_failure')
  const store = new MemoryStateStore(initialState())
  const host = new MissionHost(config(), bridge, boundaryFactory, store, async () => undefined)

  await assert.rejects(host.run(), /injected ordinary boundary failure/)

  assert.equal(boundaryFactory.startEpochCalls, 1)
  assert.equal(boundaryFactory.boundaries.length, 1)
  assert.equal(events.filter((event) => event === 'boundary:stop-epoch:thread.0:boundary_failure').length, 1)
  assert.deepEqual(bridge.terminatedGoalContexts.map((context) => context.reason), ['boundary_failure'])
  assert.deepEqual(bridge.failedEpochContexts.map((context) => context.reason), ['boundary_failure'])
  assert.equal(store.state.activeEpoch, null)
  assert.equal(store.state.completedEpochReceipts.length, 0)
})

for (const disposition of ['adopt', 'revise'] as const) {
  test(`fresh successor ${disposition} is gated, replay-bound, and becomes the full research executive`, async () => {
    const events: string[] = []
    const bridge = new FakeBridge(events)
    const hostConfig = config()
    const boundaryFactory = new FakeBoundaryFactory(
      events,
      disposition === 'adopt' ? 'successor_adopt_then_stop' : 'successor_revise_then_stop',
    )
    const store = new MemoryStateStore(initialState())
    const host = new MissionHost(hostConfig, bridge, boundaryFactory, store, async () => undefined)

    const result = await host.run()

    assert.equal(result.status, 'completed_epoch_limit')
    assert.equal(result.completedEpochs, 2)
    assert.equal(events.includes(`assert:pre-authority-denied:${disposition}`), true)
    assert.equal(events.includes(`assert:disposition-change-rejected:${disposition}`), true)
    assert.equal(
      events.filter((event) => event.startsWith(`open:fresh_successor:${disposition}:`)).length,
      2,
    )
    assert.equal(
      events.filter((event) => event === 'semantic:fresh_successor:interpret_material').length,
      2,
    )
    assert.equal(events.includes('semantic:fresh_successor:record_strategy'), true)
    assert.equal(events.includes('semantic:fresh_successor:checkpoint'), true)
    const researchReceipt = store.state.completedEpochReceipts[1]
    assert.equal(researchReceipt?.openingDisposition, disposition)
    assert.equal(researchReceipt?.nativeChildren.length, 2)
    assert.equal(researchReceipt?.disposition, disposition)
    assert.equal(typeof researchReceipt?.strategyHandle, 'string')
    assert.equal(typeof researchReceipt?.checkpointHandle, 'string')
    assert.match(
      boundaryFactory.requests[1]?.developerInstructions ?? '',
      /Exact read-only Mission owner reconstruction JSON:/,
    )
    assert.equal(boundaryFactory.boundaries.length, 2)
    assert.equal(new Set(boundaryFactory.boundaries.map((boundary) => boundary.workspaceRoot)).size, 2)
    assert.equal(events.includes('boundary:start:2'), false)
  })
}

for (const [finalMode, recoveryDisposition] of [
  ['stop', 'active_root_stopped_and_archived'],
  ['checkpoint', 'already_archived_verified'],
] as const) {
  test(`exact 2ce9 incident atomically adopts and one contextual ${finalMode} reaches the terminal boundary`, async () => {
    const events: string[] = []
    const hostConfig = config()
    const source = source2ce9State(hostConfig)
    const bridge = new IncidentBridge(hostConfig, events)
    const ownerProjection = await bridge.reconstruct('host')
    const failedInterval = ownerProjection.failed_epoch_interval as JsonObject
    const failedReference = failedInterval.reference as JsonObject
    assert.equal(failedInterval.record_handle, INCIDENT_REV6)
    assert.notEqual(
      String(failedInterval.record_handle).split('/').at(-1),
      failedReference.digest_sha256,
    )
    const store = new MemoryStateStore(source, events)
    const factory = new IncidentBoundaryFactory(
      events,
      source.activeEpoch!,
      recoveryDisposition,
      finalMode,
    )

    const result = await new MissionHost(
      hostConfig,
      bridge,
      factory,
      store,
      async () => undefined,
      undefined,
      compatibleRelease,
    ).run()

    assert.equal(result.status, 'recovery_successor_boundary')
    assert.equal(result.completedEpochs, 1)
    assert.equal(store.state.releaseSha, hostConfig.releaseSha)
    assert.equal(store.state.releaseTransitions?.length, 3)
    assert.deepEqual(store.state.releaseTransitions?.[2]?.reconciledContinuity, {
      kind: 'failed_epoch',
      handle: INCIDENT_REV6,
    })
    assert.equal(store.state.releaseTransitions?.[2]?.sourceActiveEpochThreadId, INCIDENT_SOURCE_THREAD_ID)
    assert.equal(store.state.completedEpochReceipts.length, 1)
    assert.equal(store.state.completedEpochReceipts[0]?.predecessorCheckpointHandle, INCIDENT_REV6)
    assert.equal(store.state.recoveryTerminalFailure, null)
    assert.equal(events.includes('terminate:fresh_successor'), false)
    assert.equal(events.includes('failed:fresh_successor'), false)
    assert.equal(
      store.saves.some(
        (saved) =>
          saved.releaseSha === PROVISIONAL_V3_PREDECESSOR_RELEASE_SHA &&
          saved.activeEpoch === null &&
          saved.continuity?.handle === INCIDENT_REV6,
      ),
      false,
    )
    const adoption = store.saves.find(
      (saved) => saved.releaseSha === hostConfig.releaseSha && saved.releaseTransitions?.length === 3,
    )
    assert.equal(adoption?.activeEpoch, null)
    assert.equal(adoption?.continuity?.handle, INCIDENT_REV6)
    assert.equal(factory.creates, 2)

    const transitions = structuredClone(store.state.releaseTransitions)
    const receipts = structuredClone(store.state.completedEpochReceipts)
    const restartFactory = new FakeBoundaryFactory(events)
    const restarted = await new MissionHost(
      hostConfig,
      bridge,
      restartFactory,
      store,
      async () => undefined,
      undefined,
      compatibleRelease,
    ).run()
    assert.equal(restarted.status, 'recovery_successor_boundary')
    assert.equal(restarted.completedEpochs, 0)
    assert.equal(restartFactory.boundaries.length, 0)
    assert.deepEqual(store.state.releaseTransitions, transitions)
    assert.deepEqual(store.state.completedEpochReceipts, receipts)
  })
}

test('contextual successor owner-open rejection terminalizes immediately without continuation or owner fabrication', async () => {
  const events: string[] = []
  const diagnostics: JsonObject[] = []
  const hostConfig = config()
  const source = source2ce9State(hostConfig)
  const bridge = new IncidentBridge(hostConfig, events)
  bridge.rejectOwnerOpen = true
  const store = new MemoryStateStore(source, events)
  const factory = new IncidentBoundaryFactory(
    events,
    source.activeEpoch!,
    'active_root_stopped_and_archived',
    'owner_open_reject',
  )

  const result = await new MissionHost(
    hostConfig,
    bridge,
    factory,
    store,
    async () => undefined,
    undefined,
    compatibleRelease,
    (diagnostic) => diagnostics.push({ ...diagnostic }),
  ).run()

  assert.equal(result.status, 'recovery_successor_failed')
  assert.equal(result.completedEpochs, 0)
  assert.equal(factory.creates, 2)
  assert.equal(factory.ownerOpenFailureBoundary?.readCalls, 1)
  assert.equal(factory.ownerOpenFailureBoundary?.stopCalls, 1)
  assert.deepEqual(diagnostics, [
    {
      event: 'rh_mission_host.successor_owner_open_failed',
      stage: 'successor_owner_open',
      error_type: 'MissionBridgeError',
      bridge_exit_code: 1,
      owner_error_count: 1,
    },
  ])
  assert.deepEqual(factory.ownerOpenFailureBoundary?.diagnostic, {
    status: 'error',
    error: {
      type: 'MissionBridgeError',
      message: 'RH Mission owner rejected host action open_executive_epoch',
      stage: 'successor_owner_open',
      exit_code: 1,
      owner_error_count: 1,
    },
  })
  assert.equal(
    JSON.stringify(factory.ownerOpenFailureBoundary?.diagnostic).includes('unretained owner detail'),
    false,
  )
  assert.equal(store.state.activeEpoch, null)
  assert.equal(store.state.continuity?.handle, INCIDENT_REV6)
  assert.equal(store.state.completedEpochReceipts.length, 0)
  assert.equal(store.state.releaseTransitions?.length, 3)
  assert.deepEqual(store.state.recoveryTerminalFailure, {
    sourceContinuityHandle: INCIDENT_REV6,
    replacementThreadId: INCIDENT_CONTEXTUAL_THREAD_ID,
    reason: 'boundary_failure',
    ownerFailedContinuityHandle: null,
  })
  assert.equal(
    store.saves.some(
      (saved) =>
        saved.activeEpoch?.threadId === INCIDENT_CONTEXTUAL_THREAD_ID &&
        saved.activeEpoch.openingDisposition === 'adopt' &&
        saved.activeEpoch.executiveEpochHandle === null,
    ),
    true,
  )
  assert.equal(events.filter((event) => event.startsWith('open:fresh_successor:adopt:')).length, 1)
  assert.equal(events.includes('terminate:fresh_successor'), false)
  assert.equal(events.includes('failed:fresh_successor'), false)
  assert.equal(events.filter((event) => event === 'boundary:start-epoch:1').length, 1)

  const restartFactory = new FakeBoundaryFactory(events)
  const restarted = await new MissionHost(
    hostConfig,
    bridge,
    restartFactory,
    store,
    async () => undefined,
    undefined,
    compatibleRelease,
  ).run()
  assert.equal(restarted.status, 'recovery_successor_failed')
  assert.equal(restartFactory.boundaries.length, 0)
  assert.equal(store.state.releaseTransitions?.length, 3)
})

test('owner commit before Host handle save replays exact rev7 and terminalizes the same contextual Goal once', async () => {
  const events: string[] = []
  const diagnostics: JsonObject[] = []
  const hostConfig = config()
  const source = source2ce9State(hostConfig)
  const bridge = new IncidentBridge(hostConfig, events)
  const store = new FailOnceOwnerOpenStore(source, events)
  const factory = new IncidentBoundaryFactory(
    events,
    source.activeEpoch!,
    'active_root_stopped_and_archived',
    'fail',
  )

  const result = await new MissionHost(
    hostConfig,
    bridge,
    factory,
    store,
    async () => undefined,
    undefined,
    compatibleRelease,
    (diagnostic) => diagnostics.push({ ...diagnostic }),
  ).run()

  assert.equal(result.status, 'recovery_successor_failed')
  assert.equal(factory.creates, 2)
  assert.deepEqual(diagnostics, [
    {
      event: 'rh_mission_host.successor_owner_open_failed',
      stage: 'successor_owner_open',
      error_type: 'MissionHostError',
      bridge_exit_code: null,
      owner_error_count: null,
    },
  ])
  assert.equal(store.state.activeEpoch, null)
  assert.equal(store.state.continuity?.handle, INCIDENT_REV8)
  assert.equal(store.state.releaseTransitions?.length, 3)
  assert.deepEqual(store.state.recoveryTerminalFailure, {
    sourceContinuityHandle: INCIDENT_REV6,
    replacementThreadId: INCIDENT_CONTEXTUAL_THREAD_ID,
    reason: 'boundary_failure',
    ownerFailedContinuityHandle: INCIDENT_REV8,
  })
  assert.equal(events.filter((event) => event.startsWith('open:fresh_successor:adopt:')).length, 2)
  assert.equal(events.filter((event) => event === 'owner:open-replay:7').length, 1)
  assert.equal(events.filter((event) => event === 'terminate:fresh_successor').length, 1)
  assert.equal(events.filter((event) => event === 'failed:fresh_successor').length, 1)
  assert.equal(events.filter((event) => event === 'boundary:start-epoch:1').length, 1)
  assert.equal(store.saves.some((saved) => saved.activeEpoch?.executiveEpochHandle === INCIDENT_REV7), true)

  const restartFactory = new FakeBoundaryFactory(events)
  const restarted = await new MissionHost(
    hostConfig,
    bridge,
    restartFactory,
    store,
    async () => undefined,
    undefined,
    compatibleRelease,
  ).run()
  assert.equal(restarted.status, 'recovery_successor_failed')
  assert.equal(restartFactory.boundaries.length, 0)
  assert.equal(store.state.releaseTransitions?.length, 3)
})

test('lost rev7 response plus ambiguous replay preserves active intent and restart binds the exact owner head', async () => {
  const events: string[] = []
  const diagnostics: JsonObject[] = []
  const hostConfig = config()
  const source = source2ce9State(hostConfig)
  const bridge = new IncidentBridge(hostConfig, events)
  bridge.lostOwnerOpenResponses = 2
  const store = new MemoryStateStore(source, events)
  const factory = new IncidentBoundaryFactory(
    events,
    source.activeEpoch!,
    'active_root_stopped_and_archived',
    'owner_open_reject',
  )

  await assert.rejects(
    () =>
      new MissionHost(
        hostConfig,
        bridge,
        factory,
        store,
        async () => undefined,
        undefined,
        compatibleRelease,
        (diagnostic) => diagnostics.push({ ...diagnostic }),
      ).run(),
    /successor owner open outcome is ambiguous and requires restart reconciliation/,
  )

  assert.equal(factory.ownerOpenFailureBoundary?.readCalls, 1)
  assert.equal(factory.ownerOpenFailureBoundary?.stopCalls, 0)
  assert.deepEqual(diagnostics, [
    {
      event: 'rh_mission_host.successor_owner_open_failed',
      stage: 'successor_owner_open',
      error_type: 'MissionBridgeError',
      bridge_exit_code: 1,
      owner_error_count: 0,
    },
  ])
  assert.equal(store.state.activeEpoch?.openingDisposition, 'adopt')
  assert.equal(store.state.activeEpoch?.executiveEpochHandle, null)
  assert.equal(store.state.activeEpoch?.executiveEpochId, null)
  assert.equal(store.state.continuity?.handle, INCIDENT_REV6)
  assert.equal(store.state.recoveryTerminalFailure, null)
  assert.equal(store.state.releaseTransitions?.length, 3)
  assert.equal(events.includes('terminate:fresh_successor'), false)
  assert.equal(events.includes('failed:fresh_successor'), false)

  const durableActive = structuredClone(store.state.activeEpoch!)
  const restartFactory = new IncidentBoundaryFactory(events, durableActive)
  const restarted = await new MissionHost(
    hostConfig,
    bridge,
    restartFactory,
    store,
    async () => undefined,
    undefined,
    compatibleRelease,
  ).run()

  assert.equal(restarted.status, 'recovery_successor_failed')
  assert.equal(store.state.activeEpoch, null)
  assert.equal(store.state.continuity?.handle, INCIDENT_REV8)
  assert.deepEqual(store.state.recoveryTerminalFailure, {
    sourceContinuityHandle: INCIDENT_REV6,
    replacementThreadId: INCIDENT_CONTEXTUAL_THREAD_ID,
    reason: 'dead_runner_recovery',
    ownerFailedContinuityHandle: INCIDENT_REV8,
  })
  assert.equal(store.state.releaseTransitions?.length, 3)
  assert.equal(events.filter((event) => event.startsWith('open:fresh_successor:adopt:')).length, 3)
  assert.equal(events.filter((event) => event === 'owner:open-replay:7').length, 2)
  assert.equal(events.filter((event) => event === 'terminate:fresh_successor').length, 1)
  assert.equal(events.filter((event) => event === 'failed:fresh_successor').length, 1)
})

test('failed pre-handle terminal save leaves durable intent and restart terminalizes without owner mutation', async () => {
  const events: string[] = []
  const hostConfig = config()
  const source = source2ce9State(hostConfig)
  const bridge = new IncidentBridge(hostConfig, events)
  bridge.rejectOwnerOpen = true
  const store = new FailOnceTerminalContainmentStore(source, events)
  const factory = new IncidentBoundaryFactory(
    events,
    source.activeEpoch!,
    'active_root_stopped_and_archived',
    'owner_open_reject',
  )

  await assert.rejects(
    () =>
      new MissionHost(
        hostConfig,
        bridge,
        factory,
        store,
        async () => undefined,
        undefined,
        compatibleRelease,
        () => undefined,
      ).run(),
    /successor owner open outcome is ambiguous and requires restart reconciliation/,
  )

  assert.equal(factory.ownerOpenFailureBoundary?.readCalls, 1)
  assert.equal(factory.ownerOpenFailureBoundary?.stopCalls, 1)
  assert.equal(store.state.activeEpoch?.openingDisposition, 'adopt')
  assert.equal(store.state.activeEpoch?.executiveEpochHandle, null)
  assert.equal(store.state.activeEpoch?.executiveEpochId, null)
  assert.equal(store.state.continuity?.handle, INCIDENT_REV6)
  assert.equal(store.state.recoveryTerminalFailure, null)
  assert.equal(store.state.releaseTransitions?.length, 3)
  assert.equal(events.includes('terminate:fresh_successor'), false)
  assert.equal(events.includes('failed:fresh_successor'), false)

  const durableActive = structuredClone(store.state.activeEpoch!)
  const restartFactory = new IncidentBoundaryFactory(events, durableActive, 'already_archived_verified')
  const restarted = await new MissionHost(
    hostConfig,
    bridge,
    restartFactory,
    store,
    async () => undefined,
    undefined,
    compatibleRelease,
  ).run()

  assert.equal(restarted.status, 'recovery_successor_failed')
  assert.equal(store.state.activeEpoch, null)
  assert.equal(store.state.continuity?.handle, INCIDENT_REV6)
  assert.deepEqual(store.state.recoveryTerminalFailure, {
    sourceContinuityHandle: INCIDENT_REV6,
    replacementThreadId: INCIDENT_CONTEXTUAL_THREAD_ID,
    reason: 'dead_runner_recovery',
    ownerFailedContinuityHandle: null,
  })
  assert.equal(store.state.releaseTransitions?.length, 3)
  assert.equal(events.filter((event) => event.startsWith('open:fresh_successor:adopt:')).length, 1)
  assert.equal(events.filter((event) => event === 'terminate:fresh_successor').length, 0)
  assert.equal(events.filter((event) => event === 'failed:fresh_successor').length, 0)
})

test('failed post-rev7 terminal save retains active Host state and restart adopts rev8 without duplicate owner calls', async () => {
  const events: string[] = []
  const hostConfig = config()
  const source = source2ce9State(hostConfig)
  const bridge = new IncidentBridge(hostConfig, events)
  const store = new FailOnceTerminalContainmentStore(source, events)
  const factory = new IncidentBoundaryFactory(
    events,
    source.activeEpoch!,
    'active_root_stopped_and_archived',
    'fail',
  )

  await assert.rejects(
    () =>
      new MissionHost(
        hostConfig,
        bridge,
        factory,
        store,
        async () => undefined,
        undefined,
        compatibleRelease,
      ).run(),
    /containment did not complete/,
  )

  assert.equal(store.state.activeEpoch?.openingDisposition, 'adopt')
  assert.equal(store.state.activeEpoch?.executiveEpochHandle, INCIDENT_REV7)
  assert.equal(store.state.continuity?.handle, INCIDENT_REV6)
  assert.equal(store.state.recoveryTerminalFailure, null)
  assert.equal(store.state.releaseTransitions?.length, 3)
  assert.equal(events.filter((event) => event === 'terminate:fresh_successor').length, 1)
  assert.equal(events.filter((event) => event === 'failed:fresh_successor').length, 1)

  const durableActive = structuredClone(store.state.activeEpoch!)
  const restartFactory = new IncidentBoundaryFactory(events, durableActive, 'already_archived_verified')
  const restarted = await new MissionHost(
    hostConfig,
    bridge,
    restartFactory,
    store,
    async () => undefined,
    undefined,
    compatibleRelease,
  ).run()

  assert.equal(restarted.status, 'recovery_successor_failed')
  assert.equal(store.state.activeEpoch, null)
  assert.equal(store.state.continuity?.handle, INCIDENT_REV8)
  assert.deepEqual(store.state.recoveryTerminalFailure, {
    sourceContinuityHandle: INCIDENT_REV6,
    replacementThreadId: INCIDENT_CONTEXTUAL_THREAD_ID,
    reason: 'boundary_failure',
    ownerFailedContinuityHandle: INCIDENT_REV8,
  })
  assert.equal(store.state.releaseTransitions?.length, 3)
  assert.equal(events.filter((event) => event === 'terminate:fresh_successor').length, 1)
  assert.equal(events.filter((event) => event === 'failed:fresh_successor').length, 1)
})

test('one contextual replacement failure is terminal and restart cannot start another Goal or fourth edge', async () => {
  const events: string[] = []
  const hostConfig = config()
  const source = source2ce9State(hostConfig)
  const bridge = new IncidentBridge(hostConfig, events)
  const store = new MemoryStateStore(source, events)
  const factory = new IncidentBoundaryFactory(
    events,
    source.activeEpoch!,
    'active_root_stopped_and_archived',
    'fail',
  )

  const result = await new MissionHost(
    hostConfig,
    bridge,
    factory,
    store,
    async () => undefined,
    undefined,
    compatibleRelease,
  ).run()

  assert.equal(result.status, 'recovery_successor_failed')
  assert.equal(result.completedEpochs, 0)
  assert.equal(store.state.activeEpoch, null)
  assert.equal(store.state.completedEpochReceipts.length, 0)
  assert.equal(store.state.releaseTransitions?.length, 3)
  assert.deepEqual(store.state.recoveryTerminalFailure, {
    sourceContinuityHandle: INCIDENT_REV6,
    replacementThreadId: INCIDENT_CONTEXTUAL_THREAD_ID,
    reason: 'boundary_failure',
    ownerFailedContinuityHandle: INCIDENT_REV8,
  })
  assert.equal(store.state.continuity?.handle, INCIDENT_REV8)
  assert.equal(events.filter((event) => event === 'terminate:fresh_successor').length, 1)
  assert.equal(events.filter((event) => event === 'failed:fresh_successor').length, 1)

  const ownerMutationCount = events.filter(
    (event) => event === 'terminate:fresh_successor' || event === 'failed:fresh_successor',
  ).length
  const restartFactory = new FakeBoundaryFactory(events)
  const restarted = await new MissionHost(
    hostConfig,
    bridge,
    restartFactory,
    store,
    async () => undefined,
    undefined,
    compatibleRelease,
  ).run()
  assert.equal(restarted.status, 'recovery_successor_failed')
  assert.equal(restarted.completedEpochs, 0)
  assert.equal(restartFactory.boundaries.length, 0)
  assert.equal(store.state.releaseTransitions?.length, 3)
  assert.equal(
    events.filter(
      (event) => event === 'terminate:fresh_successor' || event === 'failed:fresh_successor',
    ).length,
    ownerMutationCount,
  )
})

test('restart after contextual identity persistence but before disposition is terminal without owner mutation or another Goal', async () => {
  const events: string[] = []
  const hostConfig = config()
  const active = contextualActive(hostConfig)
  active.phase = 'pending'
  active.rootTurnId = null
  active.openingDisposition = null
  active.executiveEpochHandle = null
  active.executiveEpochId = null
  const bridge = new IncidentBridge(hostConfig, events)
  const store = new MemoryStateStore(adoptedIncidentState(hostConfig, active), events)
  const factory = new IncidentBoundaryFactory(events, active)

  const result = await new MissionHost(
    hostConfig,
    bridge,
    factory,
    store,
    async () => undefined,
    undefined,
    compatibleRelease,
  ).run()

  assert.equal(result.status, 'recovery_successor_failed')
  assert.equal(factory.creates, 1)
  assert.equal(store.state.activeEpoch, null)
  assert.equal(store.state.continuity?.handle, INCIDENT_REV6)
  assert.equal(store.state.releaseTransitions?.length, 3)
  assert.deepEqual(store.state.recoveryTerminalFailure, {
    sourceContinuityHandle: INCIDENT_REV6,
    replacementThreadId: active.threadId,
    reason: 'dead_runner_recovery',
    ownerFailedContinuityHandle: null,
  })
  assert.equal(events.some((event) => event.startsWith('open:')), false)
  assert.equal(events.includes('terminate:fresh_successor'), false)
  assert.equal(events.includes('failed:fresh_successor'), false)
  assert.equal(events.some((event) => event.startsWith('boundary:start-epoch:')), false)
})

test('restart after contextual adopt persistence with unchanged owner terminalizes without opening rev7', async () => {
  const events: string[] = []
  const hostConfig = config()
  const active = contextualActive(hostConfig)
  active.executiveEpochHandle = null
  active.executiveEpochId = null
  const bridge = new IncidentBridge(hostConfig, events)
  const store = new MemoryStateStore(adoptedIncidentState(hostConfig, active), events)
  const factory = new IncidentBoundaryFactory(events, active)

  const result = await new MissionHost(
    hostConfig,
    bridge,
    factory,
    store,
    async () => undefined,
    undefined,
    compatibleRelease,
  ).run()

  assert.equal(result.status, 'recovery_successor_failed')
  assert.equal(factory.creates, 1)
  assert.equal(store.state.activeEpoch, null)
  assert.equal(store.state.continuity?.handle, INCIDENT_REV6)
  assert.equal(store.state.releaseTransitions?.length, 3)
  assert.deepEqual(store.state.recoveryTerminalFailure, {
    sourceContinuityHandle: INCIDENT_REV6,
    replacementThreadId: active.threadId,
    reason: 'dead_runner_recovery',
    ownerFailedContinuityHandle: null,
  })
  assert.equal(events.filter((event) => event.startsWith('open:fresh_successor:adopt:')).length, 0)
  assert.equal(events.includes('owner:open-replay:7'), false)
  assert.equal(events.filter((event) => event === 'terminate:fresh_successor').length, 0)
  assert.equal(events.filter((event) => event === 'failed:fresh_successor').length, 0)
  assert.equal(events.some((event) => event.startsWith('boundary:start-epoch:')), false)
})

test('restart after owner rev7 commit replays the same open and records one rev8 terminal failure', async () => {
  const events: string[] = []
  const hostConfig = config()
  const active = contextualActive(hostConfig)
  active.executiveEpochHandle = null
  active.executiveEpochId = null
  const bridge = new IncidentBridge(hostConfig, events)
  bridge.setOpen()
  const store = new MemoryStateStore(adoptedIncidentState(hostConfig, active), events)
  const factory = new IncidentBoundaryFactory(events, active)

  const result = await new MissionHost(
    hostConfig,
    bridge,
    factory,
    store,
    async () => undefined,
    undefined,
    compatibleRelease,
  ).run()

  assert.equal(result.status, 'recovery_successor_failed')
  assert.equal(factory.creates, 1)
  assert.equal(store.state.activeEpoch, null)
  assert.equal(store.state.continuity?.handle, INCIDENT_REV8)
  assert.equal(store.state.releaseTransitions?.length, 3)
  assert.deepEqual(store.state.recoveryTerminalFailure, {
    sourceContinuityHandle: INCIDENT_REV6,
    replacementThreadId: active.threadId,
    reason: 'dead_runner_recovery',
    ownerFailedContinuityHandle: INCIDENT_REV8,
  })
  assert.equal(events.filter((event) => event.startsWith('open:fresh_successor:adopt:')).length, 1)
  assert.equal(events.filter((event) => event === 'owner:open-replay:7').length, 1)
  assert.equal(events.filter((event) => event === 'terminate:fresh_successor').length, 1)
  assert.equal(events.filter((event) => event === 'failed:fresh_successor').length, 1)
  assert.equal(events.some((event) => event.startsWith('boundary:start-epoch:')), false)
})

test('restart adopts an owner-committed contextual failure without duplicate terminate or failure calls', async () => {
  const events: string[] = []
  const hostConfig = config()
  const active = contextualActive(hostConfig)
  const bridge = new IncidentBridge(hostConfig, events)
  bridge.setFailed(active.threadId, active.executiveEpochId!, 'boundary_failure', 8)
  const store = new MemoryStateStore(adoptedIncidentState(hostConfig, active), events)
  const factory = new IncidentBoundaryFactory(
    events,
    active,
    'already_archived_verified',
    'fail',
  )

  const result = await new MissionHost(
    hostConfig,
    bridge,
    factory,
    store,
    async () => undefined,
    undefined,
    compatibleRelease,
  ).run()

  assert.equal(result.status, 'recovery_successor_failed')
  assert.equal(factory.creates, 1)
  assert.equal(events.includes('terminate:fresh_successor'), false)
  assert.equal(events.includes('failed:fresh_successor'), false)
  assert.deepEqual(store.state.recoveryTerminalFailure, {
    sourceContinuityHandle: INCIDENT_REV6,
    replacementThreadId: active.threadId,
    reason: 'boundary_failure',
    ownerFailedContinuityHandle: INCIDENT_REV8,
  })
  assert.equal(store.state.releaseTransitions?.length, 3)
})

test('2ce9 cleanup plus failed atomic save retries from the unchanged source without owner mutation', async () => {
  const events: string[] = []
  const hostConfig = config()
  const source = source2ce9State(hostConfig)
  const bridge = new IncidentBridge(hostConfig, events)
  const store = new FailOnceAdoptionStore(source, hostConfig.releaseSha)
  const firstFactory = new IncidentBoundaryFactory(
    events,
    source.activeEpoch!,
    'active_root_stopped_and_archived',
  )

  await assert.rejects(
    () =>
      new MissionHost(
        hostConfig,
        bridge,
        firstFactory,
        store,
        async () => undefined,
        undefined,
        compatibleRelease,
      ).run(),
    /one-shot adoption save failure/,
  )
  assert.equal(store.state.releaseSha, PROVISIONAL_V3_PREDECESSOR_RELEASE_SHA)
  assert.equal(store.state.activeEpoch?.threadId, INCIDENT_SOURCE_THREAD_ID)
  assert.equal(store.state.releaseTransitions?.length, 2)

  const controller = new AbortController()
  controller.abort()
  const retryFactory = new IncidentBoundaryFactory(
    events,
    source.activeEpoch!,
    'already_archived_verified',
  )
  const retried = await new MissionHost(
    hostConfig,
    bridge,
    retryFactory,
    store,
    async () => undefined,
    undefined,
    compatibleRelease,
  ).run(controller.signal)
  assert.equal(retried.status, 'operator_stopped')
  assert.equal(retryFactory.creates, 1)
  assert.equal(store.state.releaseSha, hostConfig.releaseSha)
  assert.equal(store.state.releaseTransitions?.length, 3)
  assert.equal(store.state.continuity?.handle, INCIDENT_REV6)
  assert.equal(events.includes('terminate:fresh_successor'), false)
  assert.equal(events.includes('failed:fresh_successor'), false)
})

for (const [label, mutate] of [
  ['revision 7 instead of 6', (bridge: IncidentBridge) => { bridge.headRevision = 7 }],
  ['record-handle identity mismatch', (bridge: IncidentBridge) => {
    bridge.recordHandleIdentity = 'mission-continuity:other'
  }],
  ['record-handle revision mismatch', (bridge: IncidentBridge) => { bridge.recordHandleRevision = 5 }],
  ['committed material', (bridge: IncidentBridge) => { bridge.committedMaterialReferences = ['material:x'] }],
  ['canonical effect', (bridge: IncidentBridge) => { bridge.canonicalEffect = 'changed' }],
  ['mathematical effect', (bridge: IncidentBridge) => { bridge.mathematicalEffect = 'changed' }],
  ['strategy effect', (bridge: IncidentBridge) => { bridge.strategyEffect = 'changed' }],
  ['different failure reason', (bridge: IncidentBridge) => { bridge.failureReason = 'boundary_failure' }],
] as const) {
  test(`exact 2ce9 recovery rejects owner ${label} before cleanup or adoption`, async () => {
    const events: string[] = []
    const hostConfig = config()
    const source = source2ce9State(hostConfig)
    const bridge = new IncidentBridge(hostConfig, events)
    mutate(bridge)
    const store = new MemoryStateStore(source)
    const factory = new IncidentBoundaryFactory(events, source.activeEpoch!)

    await assert.rejects(
      () =>
        new MissionHost(
          hostConfig,
          bridge,
          factory,
          store,
          async () => undefined,
          undefined,
          compatibleRelease,
        ).run(),
    )
    assert.equal(factory.creates, 0)
    assert.equal(store.state.releaseSha, PROVISIONAL_V3_PREDECESSOR_RELEASE_SHA)
    assert.equal(store.state.releaseTransitions?.length, 2)
  })
}

test('registered 2ce9 recovery rejects a pending-root cleanup claim', async () => {
  const events: string[] = []
  const hostConfig = config()
  const source = source2ce9State(hostConfig)
  const bridge = new IncidentBridge(hostConfig, events)
  const store = new MemoryStateStore(source)
  const factory = new IncidentBoundaryFactory(
    events,
    source.activeEpoch!,
    'pending_root_absent_verified',
  )

  await assert.rejects(
    () =>
      new MissionHost(
        hostConfig,
        bridge,
        factory,
        store,
        async () => undefined,
        undefined,
        compatibleRelease,
      ).run(),
    /did not verify the exact archived Goal subtree/,
  )
  assert.equal(store.state.releaseTransitions?.length, 2)
  assert.equal(store.state.releaseSha, PROVISIONAL_V3_PREDECESSOR_RELEASE_SHA)
})

test('active c11 recovery successor reconciles before two-edge adoption and one replacement stop', async () => {
  const events: string[] = []
  const boundQualifications: string[] = []
  const bridge = new FakeBridge(events)
  bridge.continuityPresent = true
  bridge.continuityHead = {
    kind: 'executive_epoch',
    identity: `epoch.${C11_SUCCESSOR_THREAD_ID}`,
    revision: 3,
  }
  const hostConfig = config()
  const store = new MemoryStateStore(c11RecoveryState(hostConfig), events)
  const firstTransition = structuredClone(store.state.releaseTransitions?.[0])
  const factory = new RecoveryThenSuccessorFactory(
    events,
    completedNativeFixture(C11_SUCCESSOR_THREAD_ID),
  )

  const result = await new MissionHost(
    hostConfig,
    (qualificationId) => {
      boundQualifications.push(qualificationId)
      return bridge
    },
    factory,
    store,
    async () => undefined,
    undefined,
    compatibleRelease,
  ).run()

  assert.equal(result.status, 'recovery_successor_boundary')
  assert.equal(result.completedEpochs, 1)
  assert.deepEqual(boundQualifications, ['qualification.rh.persisted-d51'])
  assert.equal(store.state.releaseSha, hostConfig.releaseSha)
  assert.equal(store.state.qualificationId, 'qualification.rh.persisted-d51')
  assert.equal(store.state.releaseTransitions?.length, 2)
  assert.deepEqual(store.state.releaseTransitions?.[0], firstTransition)
  assert.deepEqual(
    {
      fromReleaseSha: store.state.releaseTransitions?.[1]?.fromReleaseSha,
      toReleaseSha: store.state.releaseTransitions?.[1]?.toReleaseSha,
      sourceActiveEpochThreadId: store.state.releaseTransitions?.[1]?.sourceActiveEpochThreadId,
      reconciledContinuity: store.state.releaseTransitions?.[1]?.reconciledContinuity,
      compatibilityDigest: store.state.releaseTransitions?.[1]?.compatibilityDigest,
    },
    {
      fromReleaseSha: PROVISIONAL_V2_PREDECESSOR_RELEASE_SHA,
      toReleaseSha: hostConfig.releaseSha,
      sourceActiveEpochThreadId: C11_SUCCESSOR_THREAD_ID,
      reconciledContinuity: { kind: 'failed_epoch', handle: C11_SUCCESSOR_FAILED_HANDLE },
      compatibilityDigest: SECOND_COMPATIBILITY_DIGEST,
    },
  )
  assert.equal(store.state.completedEpochReceipts.length, 1)
  assert.equal(store.state.completedEpochReceipts[0]?.role, 'fresh_successor')
  assert.equal(
    store.state.completedEpochReceipts[0]?.predecessorCheckpointHandle,
    C11_SUCCESSOR_FAILED_HANDLE,
  )
  assert.equal(store.state.completedEpochReceipts[0]?.openingDisposition, 'stop')
  const c11Reconciled = events.indexOf(
    `state:save:${HOST_STATE_SCHEMA_VERSION}:${PROVISIONAL_V2_PREDECESSOR_RELEASE_SHA}:none`,
  )
  const currentAdopted = events.indexOf(
    `state:save:${HOST_STATE_SCHEMA_VERSION}:${hostConfig.releaseSha}:none`,
  )
  const replacementStarted = events.indexOf('boundary:start-epoch:1')
  assert.ok(c11Reconciled >= 0 && currentAdopted > c11Reconciled && replacementStarted > currentAdopted)
  assert.equal(events.includes('boundary:start-epoch:2'), false)

  const receiptSnapshot = structuredClone(store.state.completedEpochReceipts)
  const transitionSnapshot = structuredClone(store.state.releaseTransitions)
  const restartFactory = new FakeBoundaryFactory(events)
  const restarted = await new MissionHost(
    hostConfig,
    bridge,
    restartFactory,
    store,
    async () => undefined,
    undefined,
    compatibleRelease,
  ).run()
  assert.equal(restarted.status, 'recovery_successor_boundary')
  assert.equal(restarted.completedEpochs, 0)
  assert.equal(restartFactory.boundaries.length, 0)
  assert.deepEqual(store.state.completedEpochReceipts, receiptSnapshot)
  assert.deepEqual(store.state.releaseTransitions, transitionSnapshot)
})

test('already-reconciled c11 crash adopts once without a Goal before adoption', async () => {
  const events: string[] = []
  const bridge = new FakeBridge(events)
  bridge.continuityPresent = true
  bridge.continuityHead = {
    kind: 'failed_executive_epoch',
    identity: C11_SUCCESSOR_FAILED_HANDLE,
    revision: 4,
  }
  const hostConfig = config()
  const store = new MemoryStateStore(
    c11RecoveryState(hostConfig, {
      activeEpoch: null,
      continuity: {
        kind: 'failed_epoch',
        handle: C11_SUCCESSOR_FAILED_HANDLE,
        disposition: null,
        epochThreadId: C11_SUCCESSOR_THREAD_ID,
      },
    }),
    events,
  )
  const firstTransition = structuredClone(store.state.releaseTransitions?.[0])
  const factory = new FakeBoundaryFactory(events)
  const controller = new AbortController()
  controller.abort()

  const result = await new MissionHost(
    hostConfig,
    bridge,
    factory,
    store,
    async () => undefined,
    undefined,
    compatibleRelease,
  ).run(controller.signal)

  assert.equal(result.status, 'operator_stopped')
  assert.equal(factory.boundaries.length, 0)
  assert.equal(store.state.releaseTransitions?.length, 2)
  assert.deepEqual(store.state.releaseTransitions?.[0], firstTransition)
  assert.equal(store.state.releaseTransitions?.[1]?.sourceActiveEpochThreadId, C11_SUCCESSOR_THREAD_ID)
  assert.deepEqual(store.state.releaseTransitions?.[1]?.reconciledContinuity, {
    kind: 'failed_epoch',
    handle: C11_SUCCESSOR_FAILED_HANDLE,
  })
})

test('c11 reconciliation or second adoption failure preserves the c11 lineage and starts no replacement', async () => {
  const reconciliationEvents: string[] = []
  const reconciliationBridge = new FakeBridge(reconciliationEvents)
  reconciliationBridge.continuityPresent = true
  reconciliationBridge.continuityHead = {
    kind: 'executive_epoch',
    identity: `epoch.${C11_SUCCESSOR_THREAD_ID}`,
    revision: 3,
  }
  const reconciliationConfig = config()
  const reconciliationStore = new MemoryStateStore(c11RecoveryState(reconciliationConfig))
  const firstTransition = structuredClone(reconciliationStore.state.releaseTransitions)
  const failingFactory = new FailingRecoveryFactory(reconciliationEvents)

  await assert.rejects(
    () =>
      new MissionHost(
        reconciliationConfig,
        reconciliationBridge,
        failingFactory,
        reconciliationStore,
        async () => undefined,
        undefined,
        compatibleRelease,
      ).run(),
    /injected dead-runner reconciliation failure/,
  )
  assert.equal(reconciliationStore.state.releaseSha, PROVISIONAL_V2_PREDECESSOR_RELEASE_SHA)
  assert.equal(reconciliationStore.state.activeEpoch?.threadId, C11_SUCCESSOR_THREAD_ID)
  assert.deepEqual(reconciliationStore.state.releaseTransitions, firstTransition)
  assert.equal(failingFactory.startEpochCalls, 0)

  const adoptionEvents: string[] = []
  const adoptionBridge = new FakeBridge(adoptionEvents)
  adoptionBridge.continuityPresent = true
  adoptionBridge.continuityHead = {
    kind: 'failed_executive_epoch',
    identity: C11_SUCCESSOR_FAILED_HANDLE,
    revision: 4,
  }
  const adoptionConfig = config()
  const reconciled = c11RecoveryState(adoptionConfig, {
    activeEpoch: null,
    continuity: {
      kind: 'failed_epoch',
      handle: C11_SUCCESSOR_FAILED_HANDLE,
      disposition: null,
      epochThreadId: C11_SUCCESSOR_THREAD_ID,
    },
  })
  const adoptionStore = new AdoptionFailStateStore(reconciled, adoptionConfig.releaseSha)
  const adoptionFactory = new FakeBoundaryFactory(adoptionEvents)
  await assert.rejects(
    () =>
      new MissionHost(
        adoptionConfig,
        adoptionBridge,
        adoptionFactory,
        adoptionStore,
        async () => undefined,
        undefined,
        compatibleRelease,
      ).run(),
    /injected atomic adoption failure/,
  )
  assert.equal(adoptionStore.state.releaseSha, PROVISIONAL_V2_PREDECESSOR_RELEASE_SHA)
  assert.equal(adoptionStore.state.activeEpoch, null)
  assert.deepEqual(adoptionStore.state.releaseTransitions, reconciled.releaseTransitions)
  assert.equal(adoptionFactory.boundaries.length, 0)
})

for (const disposition of ['adopt', 'revise'] as const) {
  test(`two-edge replacement ${disposition} checkpoint stops at the latest restart-stable boundary`, async () => {
    const events: string[] = []
    const bridge = new FakeBridge(events)
    bridge.continuityPresent = true
    bridge.continuityHead = {
      kind: 'executive_epoch',
      identity: `epoch.${C11_SUCCESSOR_THREAD_ID}`,
      revision: 3,
    }
    const hostConfig = config()
    const store = new MemoryStateStore(c11RecoveryState(hostConfig), events)
    const scenario = disposition === 'adopt' ? 'successor_adopt_then_stop' : 'successor_revise_then_stop'
    const factory = new RecoveryThenSuccessorFactory(
      events,
      completedNativeFixture(C11_SUCCESSOR_THREAD_ID),
      scenario,
    )

    const result = await new MissionHost(
      hostConfig,
      bridge,
      factory,
      store,
      async () => undefined,
      undefined,
      compatibleRelease,
    ).run()

    assert.equal(result.status, 'recovery_successor_boundary')
    assert.equal(result.completedEpochs, 1)
    assert.equal(store.state.completedEpochReceipts.length, 1)
    assert.equal(store.state.completedEpochReceipts[0]?.openingDisposition, disposition)
    assert.equal(
      store.state.completedEpochReceipts[0]?.predecessorCheckpointHandle,
      C11_SUCCESSOR_FAILED_HANDLE,
    )
    assert.equal(events.includes('boundary:start-epoch:2'), false)
  })
}

test('restart at the completed epoch limit launches no new Goal boundary', async () => {
  const events: string[] = []
  const bridge = new FakeBridge(events)
  const hostConfig = config()
  const store = new MemoryStateStore(initialState())
  const initialFactory = new FakeBoundaryFactory(events, 'successor_revise_then_stop')

  const initial = await new MissionHost(
    hostConfig,
    bridge,
    initialFactory,
    store,
    async () => undefined,
  ).run()
  assert.equal(initial.status, 'completed_epoch_limit')
  assert.equal(store.state.completedEpochReceipts.length, 2)

  const restartFactory = new FakeBoundaryFactory(events)
  const boundaryStartsBeforeRestart = events.filter((event) => event.startsWith('boundary:start:')).length
  const restarted = await new MissionHost(
    hostConfig,
    bridge,
    restartFactory,
    store,
    async () => undefined,
  ).run()

  assert.equal(restarted.status, 'completed_epoch_limit')
  assert.equal(restarted.completedEpochs, 0)
  assert.equal(restartFactory.boundaries.length, 0)
  assert.equal(
    events.filter((event) => event.startsWith('boundary:start:')).length,
    boundaryStartsBeforeRestart,
  )
  assert.equal(store.state.completedEpochReceipts.length, 2)

  store.state.completedEpochReceipts.push({
    ...structuredClone(store.state.completedEpochReceipts[1]!),
    threadId: 'thread.overshoot',
  })
  const overshootFactory = new FakeBoundaryFactory(events)
  await assert.rejects(
    new MissionHost(hostConfig, bridge, overshootFactory, store, async () => undefined).run(),
    /completed epoch receipts exceed the configured acceptance limit/,
  )
  assert.equal(overshootFactory.boundaries.length, 0)
})

test('fresh successor stop has no semantic authority, no native child, and no checkpoint', async () => {
  const events: string[] = []
  const bridge = new FakeBridge(events)
  const hostConfig = config()
  const store = new MemoryStateStore(initialState())
  const host = new MissionHost(hostConfig, bridge, new FakeBoundaryFactory(events), store, async () => undefined)

  await host.run()

  const receipt = store.state.completedEpochReceipts[1]
  assert.equal(receipt?.openingDisposition, 'stop')
  assert.equal(receipt?.nativeDelegationCount, 0)
  assert.equal(receipt?.nativeMaterialObservationCount, 0)
  assert.deepEqual(receipt?.nativeChildren, [])
  assert.equal(receipt?.strategyHandle, null)
  assert.equal(receipt?.checkpointHandle, null)
  assert.equal(events.some((event) => event.startsWith('semantic:fresh_successor:')), false)
})

for (const [scenario, expected] of [
  ['predecessor_missing_output', /incomplete or not one direct completed child/],
  ['predecessor_unknown_marker', /exact RH role marker/],
  ['predecessor_duplicate_role', /native role more than once/],
  ['predecessor_misdepth', /one direct child/],
  ['successor_nonzero_completion', /zero native delegations/],
] as const) {
  test(`Host rejects ${scenario} before accepting an epoch receipt`, async () => {
    const events: string[] = []
    const store = new MemoryStateStore(initialState())
    const host = new MissionHost(
      config(),
      new FakeBridge(events),
      new FakeBoundaryFactory(events, scenario),
      store,
      async () => undefined,
    )

    await assert.rejects(host.run(), expected)
    assert.equal(
      store.state.completedEpochReceipts.some((receipt) =>
        scenario === 'successor_nonzero_completion'
          ? receipt.role === 'fresh_successor'
          : receipt.role === 'predecessor',
      ),
      false,
    )
  })
}

test('restart conserves an exact committed checkpoint after stopping its still-active dead Goal', async () => {
  const events: string[] = []
  const bridge = new FakeBridge(events)
  const hostConfig = config()
  const workspaceRoot = path.join(hostConfig.goalsRoot, 'epoch-crash')
  fs.mkdirSync(path.join(hostConfig.goalsRoot, 'temp'), { recursive: true })
  fs.mkdirSync(workspaceRoot, { recursive: true })
  const fixture = completedNativeFixture('thread.crash')
  const checkpointHandle = fixture.operational.checkpointHandle as string
  bridge.continuityPresent = true
  bridge.continuityHead = {
    kind: 'continuation_checkpoint',
    identity: 'checkpoint.thread.crash',
    revision: 2,
  }
  const store = new MemoryStateStore(
    initialState({
      activeEpoch: {
        role: 'predecessor',
        phase: 'registered',
        threadId: 'thread.crash',
        rootTurnId: 'turn.crash',
        sessionId: 'session.crash',
        appServerPid: 999,
        objective: 'Advance one exact RH research frontier.',
        tokenBudget: 10_000,
        wallClockMs: 60_000,
        maxConcurrentSubagents: 2,
        workspaceRoot,
        predecessorCheckpointHandle: null,
        openingDisposition: 'initial',
        executiveEpochHandle: `ctxh1/evidence/epoch.thread.crash/1/${'e'.repeat(64)}`,
        executiveEpochId: 'epoch.thread.crash',
        operational: fixture.operational,
      },
    }),
  )
  const host = new MissionHost(
    hostConfig,
    bridge,
    new RecoveryThenSuccessorFactory(events, fixture),
    store,
    async () => undefined,
  )

  const result = await host.run()

  assert.equal(result.status, 'stopped_by_successor')
  assert.equal(result.completedEpochs, 1)
  assert.equal(events.includes('boundary:recovery-stop:dead_runner_recovery'), true)
  assert.equal(events.includes('terminate:predecessor'), false)
  assert.equal(events.includes('failed:predecessor'), false)
  assert.equal(
    events.some((event) => event.startsWith(`open:fresh_successor:stop:${checkpointHandle}`)),
    true,
  )
  assert.equal(store.state.completedEpochReceipts.length, 2)
  assert.equal(store.state.completedEpochReceipts[0]?.ownerContinuityHandle, checkpointHandle)
  assert.equal(store.state.completedEpochReceipts[0]?.nativeChildren.length, 2)
})

test('restart recovers an owner-committed checkpoint missing from Host state and replay is idempotent', async () => {
  const events: string[] = []
  const bridge = new FakeBridge(events)
  const hostConfig = config()
  const workspaceRoot = path.join(hostConfig.goalsRoot, 'epoch-owner-commit-gap')
  fs.mkdirSync(path.join(hostConfig.goalsRoot, 'temp'), { recursive: true })
  fs.mkdirSync(workspaceRoot, { recursive: true })
  const fixture = completedNativeFixture('thread.crash')
  const checkpointHandle = fixture.operational.checkpointHandle as string
  const operational = structuredClone(fixture.operational)
  operational.checkpointIntent = {
    callId: 'call.checkpoint.crash',
    disposition: 'continue',
    eventOrdinal: 13,
  }
  operational.checkpointHandle = null
  operational.checkpointDisposition = null
  operational.checkpointEventOrdinal = null
  bridge.continuityPresent = true
  bridge.continuityHead = {
    kind: 'continuation_checkpoint',
    identity: 'checkpoint.thread.crash',
    revision: 2,
  }
  bridge.currentCheckpoint = {
    record_handle: checkpointHandle,
    reference: {
      kind: 'continuation_checkpoint',
      identity: 'checkpoint.thread.crash',
      revision: 2,
    },
    document: {
      kind: 'continuation_checkpoint',
      continuity_evidence_id: 'checkpoint.thread.crash',
      continuity_revision: 2,
      executive_epoch_id: 'epoch.thread.crash',
      terminal_fact: { disposition: 'continue' },
    },
  }
  const store = new MemoryStateStore(
    initialState({
      activeEpoch: {
        role: 'predecessor',
        phase: 'registered',
        threadId: 'thread.crash',
        rootTurnId: 'turn.crash',
        sessionId: 'session.crash',
        appServerPid: 999,
        objective: 'Advance one exact RH research frontier.',
        tokenBudget: 10_000,
        wallClockMs: 60_000,
        maxConcurrentSubagents: 2,
        workspaceRoot,
        predecessorCheckpointHandle: null,
        openingDisposition: 'initial',
        executiveEpochHandle: `ctxh1/evidence/epoch.thread.crash/1/${'e'.repeat(64)}`,
        executiveEpochId: 'epoch.thread.crash',
        operational,
      },
    }),
  )
  const host = new MissionHost(
    hostConfig,
    bridge,
    new RecoveryThenSuccessorFactory(events, fixture),
    store,
    async () => undefined,
  )

  const result = await host.run()

  assert.equal(result.status, 'stopped_by_successor')
  assert.equal(result.completedEpochs, 1)
  const recoveredSave = store.saves.find(
    (saved) =>
      saved.activeEpoch?.threadId === 'thread.crash' &&
      saved.activeEpoch.operational.checkpointHandle === checkpointHandle,
  )
  assert.equal(recoveredSave?.activeEpoch?.operational.checkpointIntent, null)
  assert.equal(recoveredSave?.activeEpoch?.operational.checkpointDisposition, 'continue')
  assert.equal(recoveredSave?.activeEpoch?.operational.checkpointEventOrdinal, 13)
  assert.equal(events.includes('failed:predecessor'), false)
  assert.equal(events.includes('terminate:predecessor'), false)
  assert.equal(store.state.completedEpochReceipts[0]?.ownerContinuityHandle, checkpointHandle)

  const ownerMutationCount = events.filter(
    (event) => event.startsWith('open:') || event.startsWith('semantic:') || event.startsWith('failed:'),
  ).length
  const receiptCount = store.state.completedEpochReceipts.length
  const replay = await new MissionHost(
    hostConfig,
    bridge,
    new FakeBoundaryFactory(events),
    store,
    async () => undefined,
  ).run()

  assert.equal(replay.status, 'stopped_by_successor')
  assert.equal(replay.completedEpochs, 0)
  assert.equal(store.state.completedEpochReceipts.length, receiptCount)
  assert.equal(
    events.filter(
      (event) => event.startsWith('open:') || event.startsWith('semantic:') || event.startsWith('failed:'),
    ).length,
    ownerMutationCount,
  )
})

test('restart records a failed epoch when native capture exists without a checkpoint', async () => {
  const events: string[] = []
  const bridge = new FakeBridge(events)
  bridge.continuityPresent = true
  bridge.continuityHead = { kind: 'executive_epoch', identity: 'epoch.thread.dead', revision: 1 }
  const hostConfig = config()
  const deadWorkspace = path.join(hostConfig.goalsRoot, 'epoch-dead')
  fs.mkdirSync(deadWorkspace, { recursive: true })
  const boundaryFactory = new FakeBoundaryFactory(events)
  const capturedOperational = structuredClone(completedNativeFixture('thread.dead').operational)
  for (const child of capturedOperational.nativeChildren) {
    child.interpretationHandle = null
    child.interpretationEventOrdinal = null
  }
  capturedOperational.strategyHandle = null
  capturedOperational.strategyEventOrdinal = null
  capturedOperational.checkpointHandle = null
  capturedOperational.checkpointDisposition = null
  capturedOperational.checkpointEventOrdinal = null
  const active = {
    role: 'predecessor' as const,
    phase: 'registered' as const,
    threadId: 'thread.dead',
    rootTurnId: 'turn.dead',
    sessionId: 'session.dead',
    appServerPid: 999,
    objective: 'Advance one exact RH research frontier.',
    tokenBudget: 10_000,
    wallClockMs: 60_000,
    maxConcurrentSubagents: 2,
    workspaceRoot: deadWorkspace,
    predecessorCheckpointHandle: null,
    openingDisposition: 'initial' as const,
    executiveEpochHandle: `ctxh1/evidence/epoch.thread.dead/1/${'e'.repeat(64)}`,
    executiveEpochId: 'epoch.thread.dead',
    operational: capturedOperational,
  }
  const store = new MemoryStateStore(initialState({ activeEpoch: active }))
  const host = new MissionHost(hostConfig, bridge, boundaryFactory, store, async () => undefined)
  const controller = new AbortController()
  controller.abort()

  const result = await host.run(controller.signal)

  assert.equal(result.status, 'operator_stopped')
  assert.equal(boundaryFactory.startEpochCalls, 0)
  assert.deepEqual(events.slice(0, 5), [
    'reconstruct:host:none',
    'boundary:start:0',
    'boundary:stop-epoch:thread.dead:dead_runner_recovery',
    'terminate:predecessor',
    'failed:predecessor',
  ])
  assert.equal(store.state.activeEpoch, null)
  assert.deepEqual(store.state.continuity, {
    kind: 'failed_epoch',
    handle: 'failed:thread.dead',
    disposition: null,
    epochThreadId: 'thread.dead',
  })
})

test('compatible active v1 state reconciles under persisted qualification and adopts v2 before any new Goal', async () => {
  const events: string[] = []
  const boundQualifications: string[] = []
  const bridge = new FakeBridge(events)
  bridge.continuityPresent = true
  bridge.continuityHead = { kind: 'executive_epoch', identity: 'epoch.thread.dead-v1', revision: 1 }
  const hostConfig = config()
  const fixture = completedNativeFixture('thread.dead-v1')
  const store = new MemoryStateStore(
    legacyState({ activeEpoch: failedActivePredecessor(hostConfig) }),
    events,
  )
  const factory = new RecoveryThenSuccessorFactory(events, fixture)
  const controller = new AbortController()
  controller.abort()

  const result = await new MissionHost(
    hostConfig,
    (qualificationId) => {
      boundQualifications.push(qualificationId)
      return bridge
    },
    factory,
    store,
    async () => undefined,
    undefined,
    compatibleRelease,
  ).run(controller.signal)

  assert.equal(result.status, 'operator_stopped')
  assert.equal(result.completedEpochs, 0)
  assert.equal(factory.requests.length, 0)
  assert.equal(events.some((event) => event.startsWith('boundary:start-epoch:')), false)
  assert.deepEqual(boundQualifications, ['qualification.rh.persisted-d51'])
  assert.equal(store.state.schemaVersion, HOST_STATE_SCHEMA_VERSION)
  assert.equal(store.state.releaseSha, hostConfig.releaseSha)
  assert.equal(store.state.qualificationId, 'qualification.rh.persisted-d51')
  assert.equal(store.state.activeEpoch, null)
  assert.deepEqual(store.state.continuity, {
    kind: 'failed_epoch',
    handle: 'failed:thread.dead-v1',
    disposition: null,
    epochThreadId: 'thread.dead-v1',
  })
  assert.equal(store.state.completedEpochReceipts.length, 0)
  assert.equal(store.state.releaseTransitions?.length, 1)
  const transition = store.state.releaseTransitions?.[0]
  assert.deepEqual(Object.keys(transition ?? {}).sort(), [
    'compatibilityDigest',
    'fromReleaseSha',
    'reconciledContinuity',
    'sourceActiveEpochThreadId',
    'toReleaseSha',
    'transitionedAt',
  ])
  assert.equal(transition?.fromReleaseSha, PROVISIONAL_V1_PREDECESSOR_RELEASE_SHA)
  assert.equal(transition?.toReleaseSha, hostConfig.releaseSha)
  assert.equal(transition?.sourceActiveEpochThreadId, 'thread.dead-v1')
  assert.deepEqual(transition?.reconciledContinuity, {
    kind: 'failed_epoch',
    handle: 'failed:thread.dead-v1',
  })
  assert.equal(transition?.compatibilityDigest, COMPATIBILITY_DIGEST)
  assert.equal(Number.isFinite(Date.parse(transition?.transitionedAt ?? '')), true)
  const firstV2Save = store.saves.findIndex((saved) => saved.schemaVersion === HOST_STATE_SCHEMA_VERSION)
  assert.notEqual(firstV2Save, -1)
  assert.equal(
    store.saves.slice(0, firstV2Save).every(
      (saved) =>
        saved.schemaVersion === LEGACY_HOST_STATE_SCHEMA_VERSION &&
        saved.releaseSha === PROVISIONAL_V1_PREDECESSOR_RELEASE_SHA,
    ),
    true,
  )

  const transitionSnapshot = structuredClone(store.state.releaseTransitions)
  const restartFactory = new FakeBoundaryFactory(events)
  const restarted = await new MissionHost(
    hostConfig,
    (qualificationId) => {
      boundQualifications.push(qualificationId)
      return bridge
    },
    restartFactory,
    store,
    async () => undefined,
    undefined,
    compatibleRelease,
  ).run(controller.signal)
  assert.equal(restarted.status, 'operator_stopped')
  assert.equal(restartFactory.boundaries.length, 0)
  assert.deepEqual(boundQualifications, [
    'qualification.rh.persisted-d51',
    'qualification.rh.persisted-d51',
  ])
  assert.deepEqual(store.state.releaseTransitions, transitionSnapshot)
})

test('v1 reconciliation or atomic adoption failure retains old release attribution and starts no Goal', async () => {
  const reconciliationEvents: string[] = []
  const reconciliationBridge = new FakeBridge(reconciliationEvents)
  reconciliationBridge.continuityPresent = true
  reconciliationBridge.continuityHead = {
    kind: 'executive_epoch',
    identity: 'epoch.thread.dead-v1',
    revision: 1,
  }
  const reconciliationConfig = config()
  const reconciliationStore = new MemoryStateStore(
    legacyState({ activeEpoch: failedActivePredecessor(reconciliationConfig) }),
  )
  const failingFactory = new FailingRecoveryFactory(reconciliationEvents)
  await assert.rejects(
    () =>
      new MissionHost(
        reconciliationConfig,
        reconciliationBridge,
        failingFactory,
        reconciliationStore,
        async () => undefined,
        undefined,
        compatibleRelease,
      ).run(),
    /injected dead-runner reconciliation failure/,
  )
  assert.equal(reconciliationStore.state.schemaVersion, LEGACY_HOST_STATE_SCHEMA_VERSION)
  assert.equal(reconciliationStore.state.releaseSha, PROVISIONAL_V1_PREDECESSOR_RELEASE_SHA)
  assert.equal(reconciliationStore.state.activeEpoch?.threadId, 'thread.dead-v1')
  assert.equal(failingFactory.startEpochCalls, 0)

  const adoptionEvents: string[] = []
  const adoptionBridge = new FakeBridge(adoptionEvents)
  adoptionBridge.continuityPresent = true
  adoptionBridge.continuityHead = { kind: 'executive_epoch', identity: 'epoch.thread.dead-v1', revision: 1 }
  const adoptionConfig = config()
  const adoptionStore = new AdoptionFailStateStore(
    legacyState({ activeEpoch: failedActivePredecessor(adoptionConfig) }),
    adoptionConfig.releaseSha,
  )
  const adoptionFactory = new RecoveryThenSuccessorFactory(
    adoptionEvents,
    completedNativeFixture('thread.dead-v1'),
  )
  await assert.rejects(
    () =>
      new MissionHost(
        adoptionConfig,
        adoptionBridge,
        adoptionFactory,
        adoptionStore,
        async () => undefined,
        undefined,
        compatibleRelease,
      ).run(),
    /injected atomic adoption failure/,
  )
  assert.equal(adoptionStore.state.schemaVersion, LEGACY_HOST_STATE_SCHEMA_VERSION)
  assert.equal(adoptionStore.state.releaseSha, PROVISIONAL_V1_PREDECESSOR_RELEASE_SHA)
  assert.equal(adoptionStore.state.activeEpoch, null)
  assert.equal(adoptionStore.state.continuity?.kind, 'failed_epoch')
  assert.equal(adoptionFactory.requests.length, 0)
  assert.equal(adoptionEvents.some((event) => event.startsWith('boundary:start-epoch:')), false)

  const retryStore = new MemoryStateStore(structuredClone(adoptionStore.state))
  const retryFactory = new FakeBoundaryFactory(adoptionEvents)
  const retryController = new AbortController()
  retryController.abort()
  const retryResult = await new MissionHost(
    adoptionConfig,
    adoptionBridge,
    retryFactory,
    retryStore,
    async () => undefined,
    undefined,
    compatibleRelease,
  ).run(retryController.signal)
  assert.equal(retryResult.status, 'operator_stopped')
  assert.equal(retryFactory.boundaries.length, 0)
  assert.equal(retryStore.state.schemaVersion, HOST_STATE_SCHEMA_VERSION)
  assert.equal(retryStore.state.releaseTransitions?.[0]?.sourceActiveEpochThreadId, 'thread.dead-v1')
})

test('failed-epoch recovery successor stop commits one receipt and retains natural stop status', async () => {
  const events: string[] = []
  const bridge = new FakeBridge(events)
  bridge.continuityPresent = true
  bridge.continuityHead = { kind: 'executive_epoch', identity: 'epoch.thread.dead-v1', revision: 1 }
  const hostConfig = config()
  const store = new MemoryStateStore(
    legacyState({ activeEpoch: failedActivePredecessor(hostConfig) }),
    events,
  )
  const factory = new RecoveryThenSuccessorFactory(events, completedNativeFixture('thread.dead-v1'))

  const result = await new MissionHost(
    hostConfig,
    bridge,
    factory,
    store,
    async () => undefined,
    undefined,
    compatibleRelease,
  ).run()

  assert.equal(result.status, 'stopped_by_successor')
  assert.equal(result.completedEpochs, 1)
  assert.equal(store.state.completedEpochReceipts.length, 1)
  assert.equal(store.state.completedEpochReceipts[0]?.role, 'fresh_successor')
  assert.equal(store.state.completedEpochReceipts[0]?.predecessorCheckpointHandle, 'failed:thread.dead-v1')
  assert.equal(store.state.completedEpochReceipts[0]?.openingDisposition, 'stop')
  const adoptionEvent = events.findIndex((event) =>
    event.startsWith(`state:save:${HOST_STATE_SCHEMA_VERSION}:${hostConfig.releaseSha}:none`),
  )
  const successorGoalEvent = events.indexOf('boundary:start-epoch:1')
  assert.ok(adoptionEvent >= 0 && successorGoalEvent > adoptionEvent)
  assert.equal(events.includes('boundary:start-epoch:2'), false)
})

for (const disposition of ['adopt', 'revise'] as const) {
  test(`failed-epoch recovery successor ${disposition} stops at one restart-stable recovery boundary`, async () => {
    const events: string[] = []
    const bridge = new FakeBridge(events)
    bridge.continuityPresent = true
    bridge.continuityHead = { kind: 'executive_epoch', identity: 'epoch.thread.dead-v1', revision: 1 }
    const hostConfig = config()
    const store = new MemoryStateStore(
      legacyState({ activeEpoch: failedActivePredecessor(hostConfig) }),
      events,
    )
    const scenario = disposition === 'adopt' ? 'successor_adopt_then_stop' : 'successor_revise_then_stop'
    const factory = new RecoveryThenSuccessorFactory(
      events,
      completedNativeFixture('thread.dead-v1'),
      scenario,
    )

    const result = await new MissionHost(
      hostConfig,
      bridge,
      factory,
      store,
      async () => undefined,
      undefined,
      compatibleRelease,
    ).run()

    assert.equal(result.status, 'recovery_successor_boundary')
    assert.equal(result.completedEpochs, 1)
    assert.equal(store.state.completedEpochReceipts.length, 1)
    assert.equal(store.state.completedEpochReceipts[0]?.openingDisposition, disposition)
    assert.equal(store.state.completedEpochReceipts[0]?.predecessorCheckpointHandle, 'failed:thread.dead-v1')
    assert.equal(factory.requests.length, 1)
    assert.equal(events.includes('boundary:start-epoch:2'), false)
    const adoptionEvent = events.findIndex((event) =>
      event.startsWith(`state:save:${HOST_STATE_SCHEMA_VERSION}:${hostConfig.releaseSha}:none`),
    )
    assert.ok(adoptionEvent >= 0 && events.indexOf('boundary:start-epoch:1') > adoptionEvent)

    const receiptSnapshot = structuredClone(store.state.completedEpochReceipts)
    const restartFactory = new FakeBoundaryFactory(events)
    const restarted = await new MissionHost(
      hostConfig,
      bridge,
      restartFactory,
      store,
      async () => undefined,
      undefined,
      compatibleRelease,
    ).run()
    assert.equal(restarted.status, 'recovery_successor_boundary')
    assert.equal(restarted.completedEpochs, 0)
    assert.equal(restartFactory.boundaries.length, 0)
    assert.deepEqual(store.state.completedEpochReceipts, receiptSnapshot)
  })
}

import { execFile } from 'node:child_process'
import { randomUUID } from 'node:crypto'
import fs from 'node:fs'
import path from 'node:path'

import type { MissionHostConfig } from './config.js'

const BRIDGE_REQUEST_SCHEMA_VERSION = 'mathematical_research.mission_host_bridge_request.v1'
const TOOL_RESULT_SCHEMA_VERSION = 'tool_result.v1'
const TOOL_ID = 'tool.mathematical_research.rh_mission'
const MAX_JSON_BYTES = 4 * 1024 * 1024

export type ExecutiveRole = 'predecessor' | 'fresh_successor'
export type SuccessorDisposition = 'adopt' | 'revise' | 'stop'
export type MissionHostRole = ExecutiveRole | 'host'

export type JsonObject = Record<string, unknown>

export interface MissionBridgeConfig {
  repoRoot: string
  missionWorkspaceRoot: string
  runtimeDir: string
  pythonPath: string
  missionScriptPath: string
  projectId: string
  missionId: string
  qualificationId: string
  bridgeTimeoutMs: number
}

export interface BridgeCommandOptions {
  cwd: string
  encoding: 'utf8'
  env: NodeJS.ProcessEnv
  shell: false
  windowsHide: true
  timeout: number
  maxBuffer: number
}

export interface BridgeCommandResult {
  exitCode: number
  stdout: string
  stderr: string
}

export type BridgeCommandRunner = (
  executable: string,
  args: readonly string[],
  options: BridgeCommandOptions,
) => Promise<BridgeCommandResult>

export interface OpenExecutiveEpochInput {
  role: ExecutiveRole
  openingDisposition: 'initial' | SuccessorDisposition
  rootThreadId: string
  objective: string
  tokenBudget: number
  wallClockMs: number
  maxConcurrentSubagents: number
  workspaceRoot: string
  predecessorCheckpointHandle: string | null
}

export interface ExecutiveEpochBinding {
  role: ExecutiveRole
  rootThreadId: string
  executiveEpochHandle: string
}

export interface SemanticOperationBinding {
  role: ExecutiveRole
  rootThreadId: string
  rootTurnId: string
  callId: string
  boundaryEventOrdinal: number
}

export interface GoalStopContext {
  threadId: string
  turnId: string | null
  reason: string
  containmentScope: 'goal_local' | 'mission_fence'
}

export class MissionBridgeError extends Error {
  constructor(
    message: string,
    readonly exitCode: number,
    readonly ownerErrors: readonly unknown[] = [],
  ) {
    super(message)
    this.name = 'MissionBridgeError'
  }
}

export interface MissionOwnerBridge {
  reconstruct(role: MissionHostRole, phase?: 'predecessor_complete'): Promise<JsonObject>
  openExecutiveEpoch(input: OpenExecutiveEpochInput): Promise<JsonObject>
  executeSemanticOperation(request: unknown, binding: SemanticOperationBinding): Promise<JsonObject>
  captureNativeMaterialObservation(observation: unknown, binding: ExecutiveEpochBinding): Promise<JsonObject>
  terminateGoal(context: GoalStopContext, binding: ExecutiveEpochBinding): Promise<JsonObject>
  fenceMission(context: GoalStopContext, binding: ExecutiveEpochBinding): Promise<JsonObject>
  recordFailedExecutiveEpoch(context: GoalStopContext, binding: ExecutiveEpochBinding): Promise<JsonObject>
}

function isRecord(value: unknown): value is JsonObject {
  return typeof value === 'object' && value !== null && !Array.isArray(value)
}

const defaultCommandRunner: BridgeCommandRunner = (executable, args, options) =>
  new Promise((resolve) => {
    execFile(executable, [...args], options, (error, stdout, stderr) => {
      const exitCode = typeof error?.code === 'number' ? error.code : error ? 1 : 0
      resolve({ exitCode, stdout, stderr })
    })
  })

function assertClosedToolResult(value: unknown): asserts value is JsonObject {
  if (!isRecord(value)) {
    throw new MissionBridgeError('RH Mission bridge emitted no JSON result object', 1)
  }
  const expectedKeys = ['data', 'errors', 'schema_version', 'status', 'summary', 'tool_id', 'verb', 'warnings']
  const actualKeys = Object.keys(value).sort()
  if (
    actualKeys.length !== expectedKeys.length ||
    actualKeys.some((key, index) => key !== expectedKeys[index]) ||
    value.schema_version !== TOOL_RESULT_SCHEMA_VERSION ||
    value.tool_id !== TOOL_ID ||
    value.verb !== 'host-bridge' ||
    !['ok', 'error'].includes(String(value.status)) ||
    typeof value.summary !== 'string' ||
    !isRecord(value.data) ||
    !Array.isArray(value.warnings) ||
    !Array.isArray(value.errors)
  ) {
    throw new MissionBridgeError('RH Mission bridge emitted the wrong closed result envelope', 1)
  }
}

export class PythonMissionBridge implements MissionOwnerBridge {
  private readonly config: MissionBridgeConfig

  constructor(config: MissionBridgeConfig | MissionHostConfig, private readonly run: BridgeCommandRunner = defaultCommandRunner) {
    this.config = {
      repoRoot: config.repoRoot,
      missionWorkspaceRoot: config.missionWorkspaceRoot,
      runtimeDir: config.runtimeDir,
      pythonPath: config.pythonPath,
      missionScriptPath: config.missionScriptPath,
      projectId: config.projectId,
      missionId: config.missionId,
      qualificationId: config.qualificationId,
      bridgeTimeoutMs: config.bridgeTimeoutMs,
    }
  }

  private async invoke(action: string, payload: JsonObject): Promise<JsonObject> {
    const request = {
      schema_version: BRIDGE_REQUEST_SCHEMA_VERSION,
      action,
      binding: {
        qualification_id: this.config.qualificationId,
        project_id: this.config.projectId,
        mission_id: this.config.missionId,
      },
      payload,
    }
    const encoded = `${JSON.stringify(request)}\n`
    if (Buffer.byteLength(encoded, 'utf8') > MAX_JSON_BYTES) {
      throw new MissionBridgeError('RH Mission bridge request exceeds the owner byte limit', 1)
    }
    await fs.promises.mkdir(this.config.runtimeDir, { recursive: true, mode: 0o700 })
    const requestPath = path.join(
      this.config.runtimeDir,
      `mission-bridge-request.${process.pid}.${randomUUID()}.json`,
    )
    await fs.promises.writeFile(requestPath, encoded, { encoding: 'utf8', flag: 'wx', mode: 0o600 })
    try {
      const args = [
        this.config.missionScriptPath,
        'host-bridge',
        '--workspace-root',
        this.config.missionWorkspaceRoot,
        '--project-id',
        this.config.projectId,
        '--mission-id',
        this.config.missionId,
        '--request',
        requestPath,
        '--format',
        'json',
      ] as const
      const result = await this.run(this.config.pythonPath, args, {
        cwd: this.config.repoRoot,
        encoding: 'utf8',
        env: { PYTHONUTF8: '1', PYTHONDONTWRITEBYTECODE: '1' },
        shell: false,
        windowsHide: true,
        timeout: this.config.bridgeTimeoutMs,
        maxBuffer: MAX_JSON_BYTES,
      })
      let parsed: unknown
      try {
        parsed = JSON.parse(result.stdout)
      } catch (error) {
        throw new MissionBridgeError('RH Mission bridge stdout was not one JSON object', result.exitCode, [error])
      }
      assertClosedToolResult(parsed)
      if (result.stderr.trim() || result.exitCode !== 0 || parsed.status !== 'ok') {
        throw new MissionBridgeError(
          `RH Mission owner rejected host action ${action}`,
          result.exitCode,
          parsed.errors as readonly unknown[],
        )
      }
      return parsed.data as JsonObject
    } finally {
      await fs.promises.unlink(requestPath)
    }
  }

  reconstruct(role: MissionHostRole, phase?: 'predecessor_complete'): Promise<JsonObject> {
    return this.invoke('reconstruct', {
      qualificationId: this.config.qualificationId,
      role,
      ...(phase === undefined ? {} : { phase }),
    })
  }

  openExecutiveEpoch(input: OpenExecutiveEpochInput): Promise<JsonObject> {
    return this.invoke('open_executive_epoch', {
      qualificationId: this.config.qualificationId,
      role: input.role,
      openingDisposition: input.openingDisposition,
      rootThreadId: input.rootThreadId,
      rootTurnId: null,
      objective: input.objective,
      tokenBudget: input.tokenBudget,
      wallClockMs: input.wallClockMs,
      maxConcurrentSubagents: input.maxConcurrentSubagents,
      workspaceRoot: input.workspaceRoot,
      predecessorCheckpointHandle: input.predecessorCheckpointHandle,
      predecessorTranscriptSupplied: false,
      predecessorWorkspaceSupplied: false,
    })
  }

  executeSemanticOperation(request: unknown, binding: SemanticOperationBinding): Promise<JsonObject> {
    return this.invoke('execute_semantic_operation', {
      request,
      binding: {
        qualificationId: this.config.qualificationId,
        role: binding.role,
        rootThreadId: binding.rootThreadId,
        rootTurnId: binding.rootTurnId,
        callId: binding.callId,
        boundaryEventOrdinal: binding.boundaryEventOrdinal,
      },
    })
  }

  captureNativeMaterialObservation(observation: unknown, binding: ExecutiveEpochBinding): Promise<JsonObject> {
    return this.invoke('capture_native_material_observation', {
      observation,
      binding: {
        qualificationId: this.config.qualificationId,
        role: binding.role,
        rootThreadId: binding.rootThreadId,
        executiveEpochHandle: binding.executiveEpochHandle,
      },
    })
  }

  terminateGoal(context: GoalStopContext, binding: ExecutiveEpochBinding): Promise<JsonObject> {
    return this.invoke('terminate_goal', {
      context,
      binding: {
        qualificationId: this.config.qualificationId,
        role: binding.role,
        executiveEpochHandle: binding.executiveEpochHandle,
      },
    })
  }

  fenceMission(context: GoalStopContext, binding: ExecutiveEpochBinding): Promise<JsonObject> {
    return this.invoke('fence_mission', {
      context,
      binding: {
        qualificationId: this.config.qualificationId,
        role: binding.role,
        executiveEpochHandle: binding.executiveEpochHandle,
      },
    })
  }

  recordFailedExecutiveEpoch(context: GoalStopContext, binding: ExecutiveEpochBinding): Promise<JsonObject> {
    return this.invoke('record_failed_executive_epoch', {
      context,
      binding: {
        qualificationId: this.config.qualificationId,
        role: binding.role,
        executiveEpochHandle: binding.executiveEpochHandle,
      },
    })
  }
}

import { CodexAppServerBoundary } from '../../../packages/codex-thread-core/dist/index.js'

import {
  acquireRuntimeLock,
  readMissionHostConfigFromEnvironment,
  verifyPinnedRelease,
} from './config.js'
import { PythonMissionBridge } from './mission-bridge.js'
import {
  MissionHost,
  type CodexEpochBoundaryFactory,
  type MissionOwnerBridgeFactory,
} from './mission-host.js'

function safeError(error: unknown): Record<string, unknown> {
  if (error instanceof AggregateError) {
    return {
      type: error.name,
      message: error.message,
      causes: error.errors.map((item) => safeError(item)),
    }
  }
  return {
    type: error instanceof Error ? error.name : 'Error',
    message: error instanceof Error ? error.message : String(error),
  }
}

export async function runMissionHostProcess(env: NodeJS.ProcessEnv = process.env): Promise<void> {
  if (process.argv.length !== 2) {
    throw new Error('RH Mission Host accepts no free-form argv; dispatcher binds only mission_id in mission.env')
  }
  const config = readMissionHostConfigFromEnvironment(env)
  verifyPinnedRelease(config)
  const lock = await acquireRuntimeLock(config.lockPath, config.releaseSha)
  const bridgeFactory: MissionOwnerBridgeFactory = (qualificationId) =>
    new PythonMissionBridge({ ...config, qualificationId })
  const boundaryFactory: CodexEpochBoundaryFactory = {
    create(goalWorkspaceRoot, callbacks) {
      return new CodexAppServerBoundary(config.codexCliPath, goalWorkspaceRoot, {
        restartOnUnexpectedExit: false,
        goalQualification: {
          runtimeProfile: 'linux_rh_mission',
          permissionProfileId: config.permissionProfileId,
          maxConcurrentSubagents: config.maxConcurrentSubagents,
          disabledMcpServerNames: config.disabledMcpServerNames,
          syntheticDisabledMcpServerNames: config.syntheticDisabledMcpServerNames,
          expectedModel: config.expectedModel,
          reasoningEffort: config.reasoningEffort,
          cognitivePolicyId: config.cognitivePolicyId,
          policyCanonicalSha256: config.policyCanonicalSha256,
          readOnlyRoots: [config.repoRoot],
        },
        dynamicToolHandler: callbacks.onDynamicToolCall,
        onNativeMaterialObserved: callbacks.onNativeMaterialObserved,
        onGoalTermination: callbacks.onGoalTermination,
        onMissionFence: callbacks.onMissionFence,
        onGoalEpochIdentityMaterialized: callbacks.onEpochIdentityMaterialized,
      })
    },
  }
  const host = new MissionHost(config, bridgeFactory, boundaryFactory)
  const abortController = new AbortController()
  const requestStop = () => abortController.abort()
  process.once('SIGINT', requestStop)
  process.once('SIGTERM', requestStop)

  let failure: unknown
  let failed = false
  try {
    const result = await host.run(abortController.signal)
    process.stdout.write(`${JSON.stringify({ status: 'ok', mission_id: config.missionId, result })}\n`)
  } catch (error) {
    failed = true
    failure = error
  } finally {
    process.off('SIGINT', requestStop)
    process.off('SIGTERM', requestStop)
  }
  try {
    await lock.release()
  } catch (error) {
    failure = failed
      ? new AggregateError([failure, error], 'RH Mission Host failed and its runtime lock did not release')
      : error
    failed = true
  }
  if (failed) {
    throw failure
  }
}

runMissionHostProcess().catch((error: unknown) => {
  process.stderr.write(`${JSON.stringify({ status: 'error', error: safeError(error) })}\n`)
  process.exitCode = 1
})

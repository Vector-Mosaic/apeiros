import { CodexAppServerBoundary } from '../../../packages/codex-thread-core/dist/index.js'

import {
  acquireRuntimeLock,
  readMissionHostConfigFromEnvironment,
} from './config.js'
import { MissionBridgeError, PythonMissionBridge } from './mission-bridge.js'
import {
  MissionHost,
  type CodexEpochBoundaryFactory,
  type MissionOwnerBridgeFactory,
} from './mission-host.js'
import {
  LocalAgentCommunicationsNotificationOutbox,
  clearAgentCommunicationsEnvironmentForChildren,
  readAgentCommunicationsNotificationConfig,
} from './agent-communications.js'

function safeError(error: unknown): Record<string, unknown> {
  if (error instanceof AggregateError) {
    return {
      type: error.name,
      message: error.message,
      causes: error.errors.map((item) => safeError(item)),
    }
  }
  if (error instanceof MissionBridgeError) {
    return {
      type: error.name,
      message: error.message,
      process_diagnostic: {
        exit_code: error.processDiagnostic.exitCode,
        termination_signal: error.processDiagnostic.terminationSignal,
        stderr_tail: error.processDiagnostic.stderrTail || null,
        stderr_truncated: error.processDiagnostic.stderrTruncated,
        response_error: error.processDiagnostic.responseError,
      },
      owner_errors: error.ownerErrors,
    }
  }
  return {
    type: error instanceof Error ? error.name : 'Error',
    message: error instanceof Error ? error.message : String(error),
  }
}

export async function runMissionHostProcess(env: NodeJS.ProcessEnv = process.env): Promise<void> {
  if (process.argv.length !== 2) {
    throw new Error('RH Mission Host accepts no free-form argv; the dispatcher supplies constrained environment bindings')
  }
  const notificationConfiguration = readAgentCommunicationsNotificationConfig(env)
  const config = readMissionHostConfigFromEnvironment(env)
  clearAgentCommunicationsEnvironmentForChildren(process.env)
  if (notificationConfiguration.warning !== null) {
    process.stderr.write(`${JSON.stringify({
      status: 'warning',
      subsystem: 'agent_communications',
      event: 'notification_outbox_disabled',
      reason: notificationConfiguration.warning,
    })}\n`)
  }
  const lock = await acquireRuntimeLock(config.lockPath, config.releaseSha)
  const bridgeFactory: MissionOwnerBridgeFactory = () => new PythonMissionBridge(config)
  const boundaryFactory: CodexEpochBoundaryFactory = {
    create(goalWorkspaceRoot, callbacks) {
      return new CodexAppServerBoundary(config.codexCliPath, goalWorkspaceRoot, {
        restartOnUnexpectedExit: false,
        goalPolicy: {
          permissionProfileId: config.permissionProfileId,
          expectedCliVersion: config.expectedCliVersion,
          expectedModelProvider: config.expectedModelProvider,
          expectedModel: config.expectedModel,
          reasoningEffort: config.reasoningEffort,
          modelCatalogPath: config.modelCatalogPath,
          appServerCwd: config.runtimeDir,
          protectedRoot: config.codexHome,
          readOnlyRoots: [config.repoRoot],
        },
        trustedMcpServerIds: config.trustedMcpServerIds,
        trustedAppIds: config.trustedAppIds,
        dynamicToolHandler: callbacks.onDynamicToolCall,
        onNativeMaterialObserved: callbacks.onNativeMaterialObserved,
        onGoalTermination: callbacks.onGoalTermination,
        onMissionFence: callbacks.onMissionFence,
        onGoalEpochIdentityMaterialized: callbacks.onEpochIdentityMaterialized,
      })
    },
  }
  const notificationSink = notificationConfiguration.config === null
    ? null
    : new LocalAgentCommunicationsNotificationOutbox(
        notificationConfiguration.config,
      )
  const host = new MissionHost(
    config,
    bridgeFactory,
    boundaryFactory,
    undefined,
    undefined,
    undefined,
    notificationSink,
  )
  const abortController = new AbortController()
  const requestStop = () => abortController.abort('operator_stop')
  const requestForceStop = () => abortController.abort('explicit_force_stop')
  process.once('SIGINT', requestStop)
  process.once('SIGTERM', requestStop)
  process.once('SIGUSR2', requestForceStop)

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
    process.off('SIGUSR2', requestForceStop)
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

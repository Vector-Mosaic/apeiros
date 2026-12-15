import assert from 'node:assert/strict'
import { createHash } from 'node:crypto'
import childProcess from 'node:child_process'
import { EventEmitter } from 'node:events'
import fs from 'node:fs'
import os from 'node:os'
import path from 'node:path'
import test from 'node:test'
import {
  GoalEpochMissionConsistencyError,
  GoalEpochSharedAuthorityLossError,
} from '../../../packages/codex-thread-core/dist/index.js'

import {
  consumePendingCheckpointStop,
  acquireMissionStartupLock,
  consumePendingForceStop,
  consumePendingSingleEpochCanary,
  createShutdownWaitDiagnosticLogger,
  errorClassForLog,
  jsonRpcErrorFieldsForLog,
  parseMissionHostInvocation,
  reconcileStoppedEpochAndReleaseLock,
  probeMissionSandbox,
  MissionSandboxProbeError,
  serializeErrorForLog,
  SHUTDOWN_WAIT_DIAGNOSTIC_INTERVAL_MS,
} from './main.js'
import {
  CheckpointCommittedSourceHandoffBridgeError,
  MissionBridgeError,
} from './mission-bridge.js'
import { measureMissionLaunchCompatibility } from './launch-compatibility.js'
import { ScientificContentValidationError } from './mission-host.js'
import { PINNED_MODEL_CATALOG_RELATIVE_PATH, type MissionHostConfig } from './config.js'
import { fileURLToPath } from 'node:url'

test('startup owns runtime before account and sandbox checks, and releases on either refusal', async () => {
  const root = await fs.promises.mkdtemp(path.join(os.tmpdir(), 'rh-startup-lock-'))
  const config = { lockPath: path.join(root, 'runtime.lock'), releaseSha: 'a'.repeat(40),
    codexHome: path.join(root, 'codex-home'), codexCliPath: '/fixture/codex', repoRoot: root }
  try {
    for (const failureAt of [null, 'account', 'sandbox']) {
      const calls: string[] = []
      const failure = new Error('injected refusal')
      const enter = (name: string) => {
        assert.equal(JSON.parse(fs.readFileSync(config.lockPath, 'utf8')).pid, process.pid)
        calls.push(name)
        if (name === failureAt) throw failure
      }
      const pending = acquireMissionStartupLock(config, true, {
        account: () => { enter('account'); return null }, sandbox: async () => enter('sandbox'),
      })
      if (failureAt === null) {
        const lock = await pending
        await assert.rejects(acquireMissionStartupLock(config, true, {
          account: () => assert.fail('second owner reached account'),
          sandbox: async () => assert.fail('second owner reached native probe'),
        }), /another RH Mission Host process/)
        await lock.release()
      } else {
        await assert.rejects(pending, (error) => error === failure)
      }
      assert.deepEqual(calls, failureAt === 'account' ? ['account'] : ['account', 'sandbox'])
      assert.equal(fs.existsSync(config.lockPath), false)
    }
    const lock = await acquireMissionStartupLock(config, false, {
      account: () => { assert.equal(fs.existsSync(config.lockPath), true); return null },
      sandbox: async () => assert.fail('stopped reconciliation ran the startup probe'),
    })
    await lock.release()
  } finally {
    await fs.promises.rm(root, { recursive: true, force: true })
  }
})

test('startup sandbox keeps the exact sterile probe and waits for child close after stop', async (t) => {
  const serviceHome = '/fixture/mission/home'
  t.mock.method(os, 'homedir', () => serviceHome)
  const config = { lockPath: '/fixture/runtime.lock', releaseSha: 'a'.repeat(40),
    codexHome: '/fixture/codex-home', codexCliPath: '/fixture/pinned-codex', repoRoot: '/fixture/release' }
  class ProbeChild extends EventEmitter {
    signals: NodeJS.Signals[] = []
    kill(signal: NodeJS.Signals) { this.signals.push(signal); return true }
  }
  let child = new ProbeChild()
  const spawned = t.mock.method(childProcess, 'spawn', (() => child) as unknown as typeof childProcess.spawn)
  for (const outcome of ['success', 'failure', 'stop'] as const) {
    child = new ProbeChild()
    const before = process.listeners('SIGTERM')
    let finished = false
    const pending = probeMissionSandbox(config).finally(() => { finished = true })
    const stop = process.listeners('SIGTERM').find((listener) => !before.includes(listener))!
    if (outcome === 'stop') {
      stop('SIGTERM')
      await Promise.resolve()
      assert.equal(finished, false)
      assert.deepEqual(child.signals, ['SIGTERM'])
    }
    child.emit('close', outcome === 'failure' ? 23 : 0, null)
    if (outcome === 'success') await pending
    else await assert.rejects(pending, (error) => {
      assert.ok(error instanceof MissionSandboxProbeError)
      assert.deepEqual(serializeErrorForLog(error), { type: 'MissionSandboxProbeError',
        exit_code: outcome === 'failure' ? 23 : 0, termination_signal: outcome === 'stop' ? 'SIGTERM' : null })
      return true
    })
    assert.deepEqual(process.listeners('SIGTERM'), before)
  }
  assert.deepEqual(spawned.mock.calls[0]!.arguments, [config.codexCliPath, [
    '-c', 'sandbox_mode="read-only"', '-c', 'shell_environment_policy.inherit="none"',
    '-c', 'shell_environment_policy.set.PATH="/usr/bin:/bin"', 'sandbox', '--', '/usr/bin/true',
  ], { cwd: config.repoRoot, env: { PATH: '/usr/bin:/bin', CODEX_HOME: config.codexHome,
    HOME: serviceHome }, stdio: 'inherit' }])
})

test('stopped reconciliation invocation admits only exact owner epoch and root identities', () => {
  const executiveEpochId = `epoch:${'a'.repeat(64)}`
  const rootThreadId = 'feedface-a381-7d82-88c1-5e3efff4d96f'
  assert.equal(parseMissionHostInvocation([]), null)
  assert.deepEqual(parseMissionHostInvocation(['--reconcile-stopped', executiveEpochId, rootThreadId]), {
    executiveEpochId, rootThreadId,
  })
  for (const argv of [
    ['--reconcile-stopped'],
    ['--reconcile-stopped', executiveEpochId],
    ['--reconcile-stopped', executiveEpochId, rootThreadId, '--start'],
    ['--start'],
    ['--reconcile-stopped', 'epoch:wrong', rootThreadId],
    ['--reconcile-stopped', executiveEpochId, 'thread.other'],
    ['--reconcile-stopped', executiveEpochId, 'feedface-0045-4ec3-8fe9-2173679d3dda'],
  ]) {
    assert.throws(() => parseMissionHostInvocation(argv))
  }
})

for (const operationFails of [false, true]) {
  for (const releaseFails of [false, true]) {
    test(`stopped reconciliation preserves operation failure=${operationFails} and lock-release failure=${releaseFails}`, async () => {
      const expected = { executiveEpochId: `epoch:${'a'.repeat(64)}`, rootThreadId: 'feedface-a381-7d82-88c1-5e3efff4d96f' }
      const result = { ...expected, state: 'failed_before_checkpoint' as const,
        checkpointId: null, failureReason: 'mission_consistency_failure' }
      const operationError = new GoalEpochMissionConsistencyError('PRIVATE_RECONCILIATION_FAILURE')
      const releaseError = new Error('PRIVATE_LOCK_RELEASE_FAILURE')
      const calls: string[] = []
      const operation = reconcileStoppedEpochAndReleaseLock({
        async reconcileStoppedEpoch(actual) {
          calls.push('reconcile')
          assert.deepEqual(actual, expected)
          if (operationFails) throw operationError
          return result
        },
        async close() {
          calls.push('close')
        },
      }, expected, {
        async release() {
          calls.push('release')
          if (releaseFails) throw releaseError
        },
      })
      if (!operationFails && !releaseFails) {
        assert.equal(await operation, result)
      } else {
        await assert.rejects(operation, (error) => {
          if (operationFails && releaseFails) {
            assert.ok(error instanceof AggregateError)
            assert.deepEqual(error.errors, [operationError, releaseError])
            assert.doesNotMatch(JSON.stringify(serializeErrorForLog(error)), /PRIVATE_/)
          } else {
            assert.equal(error, operationFails ? operationError : releaseError)
          }
          return true
        })
      }
      assert.deepEqual(calls, ['reconcile', 'close', 'release'])
    })
  }
}

test('stopped reconciliation waits for bridge close before releasing its runtime lock', async () => {
  const expected = { executiveEpochId: `epoch:${'a'.repeat(64)}`, rootThreadId: 'feedface-a381-7d82-88c1-5e3efff4d96f' }
  const result = { ...expected, state: 'failed_before_checkpoint' as const,
    checkpointId: null, failureReason: 'mission_consistency_failure' }
  const calls: string[] = []
  let enteredClose!: () => void
  const closeEntered = new Promise<void>((resolve) => { enteredClose = resolve })
  let finishClose!: () => void
  const mayClose = new Promise<void>((resolve) => { finishClose = resolve })
  let settled = false
  const pending = reconcileStoppedEpochAndReleaseLock({
    async reconcileStoppedEpoch(actual) {
      assert.deepEqual(actual, expected)
      calls.push('reconcile')
      return result
    },
    async close() {
      calls.push('close-start')
      enteredClose()
      await mayClose
      calls.push('close-finished')
    },
  }, expected, {
    async release() { calls.push('release') },
  }).then((value) => { settled = true; return value })
  await closeEntered
  await new Promise<void>((resolve) => setImmediate(resolve))
  assert.equal(settled, false)
  assert.deepEqual(calls, ['reconcile', 'close-start'])
  finishClose()
  assert.equal(await pending, result)
  assert.deepEqual(calls, ['reconcile', 'close-start', 'close-finished', 'release'])
})

for (const operationFails of [false, true]) {
  test(`stopped reconciliation preserves bridge close failure after operation failure=${operationFails}`, async () => {
    const expected = { executiveEpochId: `epoch:${'a'.repeat(64)}`, rootThreadId: 'feedface-a381-7d82-88c1-5e3efff4d96f' }
    const result = { ...expected, state: 'failed_before_checkpoint' as const,
      checkpointId: null, failureReason: 'mission_consistency_failure' }
    const operationError = new GoalEpochMissionConsistencyError('PRIVATE_RECONCILIATION_FAILURE')
    const closeError = new Error('PRIVATE_BRIDGE_CLOSE_FAILURE')
    const calls: string[] = []
    await assert.rejects(reconcileStoppedEpochAndReleaseLock({
      async reconcileStoppedEpoch() {
        calls.push('reconcile')
        if (operationFails) throw operationError
        return result
      },
      async close() {
        calls.push('close')
        throw closeError
      },
    }, expected, {
      async release() { calls.push('release') },
    }), (error: unknown) => {
      if (operationFails) {
        assert.ok(error instanceof AggregateError)
        assert.deepEqual(error.errors, [operationError, closeError])
      } else {
        assert.equal(error, closeError)
      }
      return true
    })
    assert.deepEqual(calls, ['reconcile', 'close', 'release'])
  })
}

test('fatal containment aggregate logs retain original typed failure and safe owner code without private content', () => {
  for (const original of [
    new GoalEpochMissionConsistencyError('PRIVATE_ORIGINAL_CONSISTENCY_FACTS'),
    new GoalEpochSharedAuthorityLossError('PRIVATE_ORIGINAL_CUSTODY_FACTS'),
  ]) {
    const callback = new MissionBridgeError('PRIVATE_CALLBACK_MESSAGE', 1, [{
      code: 'workspace_error', message: 'PRIVATE_OWNER_DETAIL',
    }])
    const error = new AggregateError([
      original,
      new AggregateError([callback], 'PRIVATE_CONTAINMENT_MESSAGE'),
    ], 'PRIVATE_OUTER_MESSAGE')
    const serialized = serializeErrorForLog(error)
    const causes = serialized.causes as Record<string, unknown>[]
    assert.equal(serialized.type, 'AggregateError')
    assert.equal(serialized.cause_count, 2)
    assert.deepEqual(causes[0], { type: 'Error', error_class: original.constructor.name })
    assert.equal(causes[1]?.type, 'AggregateError')
    const nested = causes[1]?.causes as Record<string, unknown>[]
    assert.equal(nested[0]?.type, 'MissionBridgeError')
    assert.deepEqual(nested[0]?.owner_error_codes, ['workspace_error'])
    assert.doesNotMatch(JSON.stringify(serialized), /PRIVATE_/)
  }
})

test('ordinary containment cause chains retain safe validator and owner facts without authored content', () => {
  const validation = new ScientificContentValidationError('treatment.account')
  const wrapped = new GoalEpochMissionConsistencyError('PRIVATE_CONTAINMENT_MESSAGE', {
    cause: new Error('PRIVATE_READBACK_MESSAGE', { cause: validation }),
  })
  assert.deepEqual(serializeErrorForLog(wrapped), {
    type: 'Error',
    error_class: 'GoalEpochMissionConsistencyError',
    cause: {
      type: 'Error',
      cause: { type: 'ScientificContentValidationError', validation_field: 'treatment.account' },
    },
  })
  assert.equal(errorClassForLog(validation), 'ScientificContentValidationError')
  const bridge = new MissionBridgeError('PRIVATE_BRIDGE_MESSAGE', 1, [
    { code: 'workspace_error', message: 'PRIVATE_OWNER_BODY' },
  ])
  const serialized = serializeErrorForLog(new Error('PRIVATE_WRAPPER_MESSAGE', { cause: bridge }))
  assert.deepEqual((serialized.cause as Record<string, unknown>).owner_error_codes, ['workspace_error'])
  assert.doesNotMatch(JSON.stringify([serializeErrorForLog(wrapped), serialized]), /PRIVATE_/)
})

test('workspace owner diagnostics retain closed failure types without exposing owner messages or arbitrary class names', () => {
  const serialized = serializeErrorForLog(new MissionBridgeError('PRIVATE_BRIDGE_MESSAGE', 2, [
    { code: 'workspace_error', owner_error_type: 'StaleWriterError', message: 'PRIVATE_OWNER_BODY' },
    { code: 'workspace_error', owner_error_type: 'WorkspaceIntegrityError', message: 'PRIVATE_SQL' },
    { code: 'workspace_error', owner_error_type: 'PRIVATE_CLASS_NAME' },
    { code: 'other_error', owner_error_type: 'WorkspaceStoreError' },
    { code: 'workspace_error', owner_error_type: 'StaleWriterError' },
  ]))
  assert.deepEqual(serialized.owner_error_types, ['StaleWriterError', 'WorkspaceIntegrityError'])
  assert.doesNotMatch(JSON.stringify(serialized), /PRIVATE_/)
})

test('error cause diagnostics reject raw fields, non-errors and accessors', () => {
  const validation = new ScientificContentValidationError('treatment.account')
  Object.defineProperty(validation, 'field', { value: 'PRIVATE_AUTHORED_VALUE' })
  assert.deepEqual(serializeErrorForLog(validation), {
    type: 'ScientificContentValidationError', validation_field: null,
  })
  assert.deepEqual(serializeErrorForLog(new Error('PRIVATE_MESSAGE', { cause: 'PRIVATE_CAUSE' })), {
    type: 'Error', cause: { type: 'UnknownError' },
  })
  const accessor = new Error('PRIVATE_MESSAGE')
  Object.defineProperty(accessor, 'cause', { get() { throw new Error('PRIVATE_GETTER') } })
  assert.deepEqual(serializeErrorForLog(accessor), { type: 'Error', cause_unavailable: 'accessor' })
})

test('cause diagnostics are cycle-safe without treating repeated sibling errors as cycles', () => {
  const cyclic = new Error('PRIVATE_CYCLE')
  cyclic.cause = cyclic
  assert.deepEqual(serializeErrorForLog(cyclic), {
    type: 'Error', cause: { type: 'Error', truncated: 'cycle' },
  })
  const aggregate = new AggregateError([], 'PRIVATE_AGGREGATE')
  aggregate.errors.push(aggregate)
  assert.deepEqual(serializeErrorForLog(aggregate), {
    type: 'AggregateError', cause_count: 1, causes: [{ type: 'Error', truncated: 'cycle' }],
  })
  const shared = new Error('PRIVATE_SHARED')
  assert.deepEqual(serializeErrorForLog(new AggregateError([shared, shared])), {
    type: 'AggregateError', cause_count: 2, causes: [{ type: 'Error' }, { type: 'Error' }],
  })
})

test('cause diagnostics bound deep and wide trees and mark omitted branches', () => {
  let deep = new Error('PRIVATE_LEAF')
  for (let index = 0; index < 100; index += 1) deep = new Error('PRIVATE_WRAPPER', { cause: deep })
  const serializedDeep = serializeErrorForLog(deep)
  let cursor = serializedDeep
  let depth = 0
  while (cursor.cause !== undefined) {
    cursor = cursor.cause as Record<string, unknown>
    depth += 1
  }
  assert.equal(depth, 8)
  assert.deepEqual(cursor, { type: 'Error', truncated: 'depth_limit' })
  const wide = new AggregateError(Array.from({ length: 100 }, () => new Error('PRIVATE_MEMBER')))
  wide.cause = new Error('PRIVATE_AGGREGATE_CAUSE')
  const serializedWide = serializeErrorForLog(wide)
  assert.equal(serializedWide.cause_count, 100)
  assert.equal((serializedWide.causes as unknown[]).length, 31)
  assert.equal(serializedWide.causes_omitted, 69)
  assert.equal(serializedWide.cause_omitted, true)
  assert.doesNotMatch(JSON.stringify([serializedDeep, serializedWide]), /PRIVATE_/)
})

test('committed checkpoint handoff failures retain safe operational facts without private content', () => {
  const checkpoint = {
    checkpoint_id: `checkpoint:${'a'.repeat(64)}`,
    executive_epoch_id: `epoch:${'b'.repeat(64)}`,
    state: 'checkpointed',
  }
  for (const expected of [
    {
      continuationSafety: 'unsafe' as const,
      sourcePublicationState: 'published' as const,
      reasonCode: 'checkpoint_source_reacquisition_failed',
      wrap: (cause: Error) => new GoalEpochSharedAuthorityLossError(
        'PRIVATE_SHARED_AUTHORITY_DETAIL',
        { cause },
      ),
    },
    {
      continuationSafety: 'unverified' as const,
      sourcePublicationState: 'unknown' as const,
      reasonCode: 'checkpoint_source_writer_state_unverified',
      wrap: (cause: Error) => new GoalEpochMissionConsistencyError(
        'PRIVATE_CONSISTENCY_DETAIL',
        { cause },
      ),
    },
    {
      continuationSafety: 'safe' as const,
      sourcePublicationState: 'unknown' as const,
      reasonCode: 'checkpoint_source_path_unsafe',
      wrap: (cause: Error) => new GoalEpochMissionConsistencyError(
        'PRIVATE_SAFE_WRITER_SOURCE_DETAIL',
        { cause },
      ),
    },
  ]) {
    const bridgeError = new CheckpointCommittedSourceHandoffBridgeError(
      1,
      [{ code: 'checkpoint_committed_source_handoff_failed', message: 'PRIVATE_OWNER' }],
      null,
      {
        exitCode: 1,
        terminationSignal: null,
        stderrTail: 'PRIVATE_STDERR',
        stderrTruncated: false,
        responseError: 'PRIVATE_RESPONSE',
      },
      checkpoint,
      expected.continuationSafety,
      expected.sourcePublicationState,
      expected.reasonCode,
    )
    const serialized = serializeErrorForLog(expected.wrap(bridgeError))
    assert.deepEqual(serialized.checkpoint_source_handoff, {
      checkpoint_completed: true,
      checkpoint_id: checkpoint.checkpoint_id,
      executive_epoch_id: checkpoint.executive_epoch_id,
      checkpoint_state: 'checkpointed',
      source_publication_state: expected.sourcePublicationState,
      source_handoff_failure_code: expected.reasonCode,
      continuation_safety: expected.continuationSafety,
    })
    assert.doesNotMatch(JSON.stringify(serialized), /PRIVATE_/)
  }
})

test('inconclusive compatibility reports sizes without prompt content or an artificial refusal', (t) => {
  const sourceRoot = path.resolve(path.dirname(fileURLToPath(import.meta.url)), '../../../../..')
  const config = { expectedModel: 'gpt-6.3-astra', reasoningEffort: 'ultra', expectedCliVersion: '0.177.4',
    modelCatalogPath: path.join(sourceRoot, PINNED_MODEL_CATALOG_RELATIVE_PATH) } as MissionHostConfig
  // This source asset supplies the fixture bytes. Only its installed ownership
  // is modeled; actual mode/type/symlink checks and catalog contents stay real.
  const nativeLstatSync = fs.lstatSync
  t.mock.method(fs, 'lstatSync', ((...args: Parameters<typeof fs.lstatSync>) => {
    const stat = Reflect.apply(nativeLstatSync, fs, args) as fs.Stats | fs.BigIntStats | undefined
    if (!stat || args[0] !== config.modelCatalogPath) return stat
    return Object.assign(Object.create(Object.getPrototypeOf(stat)), stat, {
      uid: typeof stat.uid === 'bigint' ? 0n : 0,
    })
  }) as typeof fs.lstatSync)
  const report = measureMissionLaunchCompatibility(config, {
    objective: 'PRIVATE_OBJECTIVE', developerInstructions: 'PRIVATE_PROOF_🧭'.repeat(40000),
    dynamicTools: [], environments: [{ environmentId: 'local', cwd: '/private/fixture' }],
    selectedCapabilities: { localRoots: [], mcpServers: [], apps: [], browser: null },
  }, 'resume_suspended_goal')
  assert.equal(report.status, 'inconclusive')
  assert.equal(report.admission_effect, 'informational_only')
  assert.ok(report.unmeasured.includes('retained_native_thread_history'))
  assert.equal(report.history_erasure_claimed, false)
  assert.doesNotMatch(JSON.stringify(report), /PRIVATE_OBJECTIVE|PRIVATE_PROOF|private\/fixture|cursor_mac_key/)
})

test('Mission Host error logs remove raw bridge and owner content while retaining safe diagnostics', () => {
  const stderrTail = 'SECRET_TOKEN proof: hidden_zero_claim'
  const responseError = 'SECRET_RESPONSE rejected proof body'
  const error = new MissionBridgeError(
    'SECRET_EXCEPTION arbitrary bridge message',
    23,
    [
      {
        code: 'workspace_error',
        message: 'SECRET_OWNER_BODY unsupported owner kind',
        proof: 'hidden mathematical content',
      },
      {
        code: 'unsafe code containing SECRET_CODE_BODY',
        message: 'another secret owner body',
      },
    ],
    'SIGTERM',
    {
      exitCode: 23,
      terminationSignal: 'SIGTERM',
      stderrTail,
      stderrTruncated: true,
      responseError,
    },
  )

  const serialized = serializeErrorForLog(error)
  const output = JSON.stringify(serialized)

  assert.doesNotMatch(
    output,
    /SECRET_TOKEN|hidden_zero_claim|SECRET_RESPONSE|SECRET_EXCEPTION|SECRET_OWNER_BODY|hidden mathematical content|SECRET_CODE_BODY|another secret owner body/,
  )
  assert.equal(serialized.type, 'MissionBridgeError')
  assert.equal(serialized.owner_error_count, 2)
  assert.deepEqual(serialized.owner_error_codes, ['workspace_error'])
  assert.deepEqual(serialized.process_diagnostic, {
    exit_code: 23,
    termination_signal: 'SIGTERM',
    stderr_tail_present: true,
    stderr_tail_character_count: Array.from(stderrTail).length,
    stderr_tail_byte_count: Buffer.byteLength(stderrTail, 'utf8'),
    stderr_tail_sha256: createHash('sha256').update(stderrTail, 'utf8').digest('hex'),
    stderr_truncated: true,
    response_error_present: true,
  })
})

test('Mission Host error logs do not trust arbitrary exception names or aggregate messages', () => {
  const arbitrary = new Error('SECRET_GENERIC_MESSAGE proof body')
  arbitrary.name = 'SECRET_CONTROLLED_CLASS'
  const aggregate = new AggregateError(
    [arbitrary, 'SECRET_NON_ERROR_VALUE'],
    'SECRET_AGGREGATE_MESSAGE',
  )

  const serialized = serializeErrorForLog(aggregate)
  const output = JSON.stringify(serialized)

  assert.doesNotMatch(
    output,
    /SECRET_GENERIC_MESSAGE|SECRET_CONTROLLED_CLASS|SECRET_NON_ERROR_VALUE|SECRET_AGGREGATE_MESSAGE/,
  )
  assert.deepEqual(serialized, {
    type: 'AggregateError',
    cause_count: 2,
    causes: [{ type: 'Error' }, { type: 'UnknownError' }],
  })
  assert.equal(errorClassForLog(arbitrary), 'Error')
  assert.equal(errorClassForLog(aggregate), 'AggregateError')
  assert.equal(errorClassForLog('SECRET_NON_ERROR_VALUE'), 'UnknownError')
})

test('Mission Host error logs retain only an allowlisted concrete error class', () => {
  class JsonRpcResponseError extends Error {
    readonly jsonRpcCode = -32602

    constructor(readonly jsonRpcMethod: unknown) {
      super('SECRET_RPC_RESPONSE_BODY')
    }
  }
  class SecretControlledClass extends Error {}

  const responseError = new JsonRpcResponseError('thread/resume')
  assert.equal(errorClassForLog(responseError), 'JsonRpcResponseError')
  assert.deepEqual(jsonRpcErrorFieldsForLog(responseError), {
    json_rpc_code: -32602,
    json_rpc_code_present: true,
    json_rpc_method: 'thread/resume',
  })
  assert.deepEqual(jsonRpcErrorFieldsForLog(new Error()), {})
  assert.equal(errorClassForLog(new SecretControlledClass()), 'Error')
})

test('Mission Host RPC error logs omit arbitrary outgoing method strings', () => {
  class JsonRpcResponseError extends Error {
    readonly jsonRpcCode = -32601

    constructor(readonly jsonRpcMethod: unknown) {
      super('SECRET_RPC_RESPONSE_BODY')
    }
  }

  const fields = jsonRpcErrorFieldsForLog(
    new JsonRpcResponseError('SECRET_ARBITRARY_RPC_METHOD'),
  )

  assert.deepEqual(fields, {
    json_rpc_code: -32601,
    json_rpc_code_present: true,
  })
  assert.doesNotMatch(JSON.stringify(fields), /SECRET_ARBITRARY_RPC_METHOD|SECRET_RPC_RESPONSE_BODY/)
  assert.deepEqual(jsonRpcErrorFieldsForLog(new JsonRpcResponseError(null)), {
    json_rpc_code: -32601,
    json_rpc_code_present: true,
  })
})

test('failed pending force reconciliation retains the marker and does not create a normal Host', async () => {
  const root = await fs.promises.mkdtemp(path.join(os.tmpdir(), 'rh-force-intent-'))
  const markerPath = path.join(root, 'force-stop.pending')
  await fs.promises.writeFile(markerPath, '', { flag: 'wx' })
  let hostCount = 0
  try {
    await assert.rejects(
      consumePendingForceStop(root, () => {
        hostCount += 1
        return {
          async reconcilePendingExplicitForceStop(): Promise<void> {
            throw new Error('owner reconciliation failed')
          },
        }
      }),
      /owner reconciliation failed/,
    )

    assert.equal(hostCount, 1)
    assert.equal(fs.existsSync(markerPath), true)
  } finally {
    await fs.promises.rm(root, { recursive: true, force: true })
  }
})

test('pending force reconciliation retains its marker until bridge close finishes', async () => {
  const root = await fs.promises.mkdtemp(path.join(os.tmpdir(), 'rh-force-close-order-'))
  const markerPath = path.join(root, 'force-stop.pending')
  const calls: string[] = []
  let enteredClose!: () => void
  const closeEntered = new Promise<void>((resolve) => { enteredClose = resolve })
  let finishClose!: () => void
  const mayClose = new Promise<void>((resolve) => { finishClose = resolve })
  let settled = false
  await fs.promises.writeFile(markerPath, '', { flag: 'wx' })
  try {
    const pending = consumePendingForceStop(root, () => {
      calls.push('create')
      return {
        async reconcilePendingExplicitForceStop() {
          calls.push('reconcile')
        },
        async close() {
          calls.push('close-start')
          enteredClose()
          await mayClose
          calls.push('close-finished')
        },
      }
    }).then(() => { settled = true })
    await closeEntered
    await new Promise<void>((resolve) => setImmediate(resolve))
    assert.equal(settled, false)
    assert.deepEqual(calls, ['create', 'reconcile', 'close-start'])
    assert.equal(fs.existsSync(markerPath), true)
    finishClose()
    await pending
    assert.deepEqual(calls, ['create', 'reconcile', 'close-start', 'close-finished'])
    assert.equal(fs.existsSync(markerPath), false)
    await consumePendingForceStop(root, () => assert.fail('consumed marker created another Host'))
  } finally {
    finishClose()
    await fs.promises.rm(root, { recursive: true, force: true })
  }
})

for (const operationFails of [false, true]) {
  test(`pending force reconciliation preserves its marker on bridge close failure after operation failure=${operationFails}`, async () => {
    const root = await fs.promises.mkdtemp(path.join(os.tmpdir(), 'rh-force-close-failure-'))
    const markerPath = path.join(root, 'force-stop.pending')
    const operationError = new Error('PRIVATE_FORCE_RECONCILIATION_FAILURE')
    const closeError = new Error('PRIVATE_BRIDGE_CLOSE_FAILURE')
    const calls: string[] = []
    try {
      await fs.promises.writeFile(markerPath, '', { flag: 'wx' })
      await assert.rejects(consumePendingForceStop(root, () => {
        calls.push('create')
        return {
          async reconcilePendingExplicitForceStop() {
            calls.push('reconcile')
            if (operationFails) throw operationError
          },
          async close() {
            calls.push('close')
            throw closeError
          },
        }
      }), (error: unknown) => {
        if (operationFails) {
          assert.ok(error instanceof AggregateError)
          assert.deepEqual(error.errors, [operationError, closeError])
        } else {
          assert.equal(error, closeError)
        }
        return true
      })
      assert.deepEqual(calls, ['create', 'reconcile', 'close'])
      assert.equal(fs.existsSync(markerPath), true)
      assert.equal(await fs.promises.readFile(markerPath, 'utf8'), '')
    } finally {
      await fs.promises.rm(root, { recursive: true, force: true })
    }
  })
}

test('checkpoint-stop intent is consumed exactly once from a regular marker', async () => {
  const root = await fs.promises.mkdtemp(path.join(os.tmpdir(), 'rh-checkpoint-stop-intent-'))
  const markerPath = path.join(root, 'checkpoint-stop.pending')
  try {
    assert.equal(await consumePendingCheckpointStop(root), false)
    await fs.promises.writeFile(markerPath, '', { flag: 'wx' })
    assert.equal(await consumePendingCheckpointStop(root), true)
    assert.equal(fs.existsSync(markerPath), false)
    assert.equal(await consumePendingCheckpointStop(root), false)
  } finally {
    await fs.promises.rm(root, { recursive: true, force: true })
  }
})

test('checkpoint-stop intent ignores a non-file marker without consuming it', async () => {
  const root = await fs.promises.mkdtemp(path.join(os.tmpdir(), 'rh-checkpoint-stop-invalid-'))
  const markerPath = path.join(root, 'checkpoint-stop.pending')
  await fs.promises.mkdir(markerPath)
  try {
    assert.equal(await consumePendingCheckpointStop(root), false)
    assert.equal(fs.existsSync(markerPath), true)
  } finally {
    await fs.promises.rm(root, { recursive: true, force: true })
  }
})

test('checkpoint-stop intent ignores nonempty material without consuming it', async () => {
  const root = await fs.promises.mkdtemp(path.join(os.tmpdir(), 'rh-checkpoint-stop-nonempty-'))
  const markerPath = path.join(root, 'checkpoint-stop.pending')
  await fs.promises.writeFile(markerPath, 'not-an-intent')
  try {
    assert.equal(await consumePendingCheckpointStop(root), false)
    assert.equal(await fs.promises.readFile(markerPath, 'utf8'), 'not-an-intent')
  } finally {
    await fs.promises.rm(root, { recursive: true, force: true })
  }
})

test('checkpoint-stop cancellation that wins the consume race remains a benign clear', async () => {
  const root = await fs.promises.mkdtemp(path.join(os.tmpdir(), 'rh-checkpoint-stop-clear-race-'))
  const markerPath = path.join(root, 'checkpoint-stop.pending')
  const originalUnlink = fs.promises.unlink
  await fs.promises.writeFile(markerPath, '', { flag: 'wx' })
  try {
    fs.promises.unlink = async (target: fs.PathLike): Promise<void> => {
      await originalUnlink(target)
      const error = new Error('already cleared') as NodeJS.ErrnoException
      error.code = 'ENOENT'
      throw error
    }
    assert.equal(await consumePendingCheckpointStop(root), false)
    assert.equal(fs.existsSync(markerPath), false)
  } finally {
    fs.promises.unlink = originalUnlink
    await fs.promises.rm(root, { recursive: true, force: true })
  }
})

test('single-epoch canary intent is consumed exactly once from a regular marker', async () => {
  const root = await fs.promises.mkdtemp(path.join(os.tmpdir(), 'rh-single-epoch-canary-intent-'))
  const markerPath = path.join(root, 'single-epoch-canary.pending')
  const hostStatePath = path.join(root, 'mission-host-state.json')
  const hostStateBytes = Buffer.from('{"activeGoal":null,"schemaVersion":"sentinel"}\n')
  try {
    assert.equal(await consumePendingSingleEpochCanary(root), false)
    await fs.promises.writeFile(hostStatePath, hostStateBytes, { flag: 'wx' })
    await fs.promises.writeFile(markerPath, '', { flag: 'wx' })
    assert.equal(await consumePendingSingleEpochCanary(root), true)
    assert.equal(fs.existsSync(markerPath), false)
    assert.deepEqual(await fs.promises.readFile(hostStatePath), hostStateBytes)
    assert.equal(await consumePendingSingleEpochCanary(root), false)
    assert.deepEqual(await fs.promises.readFile(hostStatePath), hostStateBytes)
  } finally {
    await fs.promises.rm(root, { recursive: true, force: true })
  }
})

test('single-epoch canary rejects invalid marker material without consuming it', async () => {
  const directoryRoot = await fs.promises.mkdtemp(path.join(os.tmpdir(), 'rh-single-epoch-invalid-'))
  const directoryMarker = path.join(directoryRoot, 'single-epoch-canary.pending')
  await fs.promises.mkdir(directoryMarker)
  try {
    await assert.rejects(
      consumePendingSingleEpochCanary(directoryRoot),
      /single-epoch canary marker must be an empty regular file/,
    )
    assert.equal(fs.existsSync(directoryMarker), true)
  } finally {
    await fs.promises.rm(directoryRoot, { recursive: true, force: true })
  }

  const nonemptyRoot = await fs.promises.mkdtemp(path.join(os.tmpdir(), 'rh-single-epoch-nonempty-'))
  const nonemptyMarker = path.join(nonemptyRoot, 'single-epoch-canary.pending')
  await fs.promises.writeFile(nonemptyMarker, 'not-an-intent')
  try {
    await assert.rejects(
      consumePendingSingleEpochCanary(nonemptyRoot),
      /single-epoch canary marker must be an empty regular file/,
    )
    assert.equal(await fs.promises.readFile(nonemptyMarker, 'utf8'), 'not-an-intent')
  } finally {
    await fs.promises.rm(nonemptyRoot, { recursive: true, force: true })
  }
})

test('single-epoch canary rejects a symlink marker without consuming its target', async (context) => {
  const root = await fs.promises.mkdtemp(path.join(os.tmpdir(), 'rh-single-epoch-symlink-'))
  const targetPath = path.join(root, 'target')
  const markerPath = path.join(root, 'single-epoch-canary.pending')
  await fs.promises.writeFile(targetPath, '')
  try {
    try {
      await fs.promises.symlink(targetPath, markerPath, 'file')
    } catch (error) {
      if (['EPERM', 'EACCES'].includes(String((error as NodeJS.ErrnoException).code))) {
        context.skip('file symlink creation is unavailable on this platform')
        return
      }
      throw error
    }
    await assert.rejects(
      consumePendingSingleEpochCanary(root),
      /single-epoch canary marker must be an empty regular file/,
    )
    assert.equal((await fs.promises.lstat(markerPath)).isSymbolicLink(), true)
    assert.equal(await fs.promises.readFile(targetPath, 'utf8'), '')
  } finally {
    await fs.promises.rm(root, { recursive: true, force: true })
  }
})

test('single-epoch canary cancellation that wins the consume race remains a benign clear', async () => {
  const root = await fs.promises.mkdtemp(path.join(os.tmpdir(), 'rh-single-epoch-clear-race-'))
  const markerPath = path.join(root, 'single-epoch-canary.pending')
  const originalUnlink = fs.promises.unlink
  await fs.promises.writeFile(markerPath, '', { flag: 'wx' })
  try {
    fs.promises.unlink = async (target: fs.PathLike): Promise<void> => {
      await originalUnlink(target)
      const error = new Error('already cleared') as NodeJS.ErrnoException
      error.code = 'ENOENT'
      throw error
    }
    assert.equal(await consumePendingSingleEpochCanary(root), false)
    assert.equal(fs.existsSync(markerPath), false)
  } finally {
    fs.promises.unlink = originalUnlink
    await fs.promises.rm(root, { recursive: true, force: true })
  }
})

test('createShutdownWaitDiagnosticLogger emits structured bounded diagnostics, deduplicates within interval, and re-logs on change or interval', () => {
  let clock = 0
  const lines: string[] = []
  const logger = createShutdownWaitDiagnosticLogger({
    subsystem: 'participant_shutdown',
    operationId: 'shutdown-op-1',
    write: line => { lines.push(line) },
    now: () => clock,
    describeFailure: () => ({ error_class: 'Error', outcome: 'unresolved', execution_id: 'exec-1', site: 'pause_execution' }),
  })

  const pendingPassA = {
    status: 'pending',
    unresolved_execution_ids: ['exec-b', 'exec-a'],
    participants: [
      { execution_id: 'exec-b', state: 'retained_execution', stop_check: 'participant_stop_not_established',
        calculations: { status: 'pending' }, nativeOutputs: { status: 'ready' }, secret_blob: 'PRIVATE_LEAK' },
      { execution_id: 'exec-a', status: 'pending', reason: 'operator_parking_evidence_changed',
        stop_check: 'operator_parking_evidence_changed' },
      { execution_id: 'exec-settled', state: 'parked', calculations: { status: 'ready' }, nativeOutputs: { status: 'ready' } },
    ],
  }
  const statusReady = { host: { recovery: { status: 'ready', operations: [] } } }

  // First non-settled pass logs immediately.
  assert.equal(logger.recordPending(pendingPassA, statusReady), true)
  assert.equal(lines.length, 1)
  assert.doesNotMatch(lines[0]!, /PRIVATE_LEAK/)
  assert.deepEqual(JSON.parse(lines[0]!), {
    status: 'pending',
    subsystem: 'participant_shutdown',
    operation_id: 'shutdown-op-1',
    participants_status: 'pending',
    recovery_status: 'ready',
    unresolved_count: 2,
    unresolved_execution_ids: ['exec-a', 'exec-b'],
    stop_checks: [
      { execution_id: 'exec-a', stop_check: 'operator_parking_evidence_changed', status: 'pending', reason: 'operator_parking_evidence_changed' },
      { execution_id: 'exec-b', stop_check: 'participant_stop_not_established', state: 'retained_execution', calculations_status: 'pending', native_outputs_status: 'ready' },
    ],
  })

  // Identical state (even with different input row ordering) is suppressed within interval.
  clock = 5_000
  const pendingPassAReordered = {
    status: 'pending',
    unresolved_execution_ids: ['exec-a', 'exec-b'],
    participants: [...pendingPassA.participants].reverse(),
  }
  assert.equal(logger.recordPending(pendingPassAReordered, statusReady), false)
  clock = 29_999
  assert.equal(logger.recordPending(pendingPassA, statusReady), false)
  assert.equal(lines.length, 1)

  // Once interval elapses, re-emits with suppressed_polls count.
  clock = SHUTDOWN_WAIT_DIAGNOSTIC_INTERVAL_MS
  assert.equal(logger.recordPending(pendingPassA, statusReady), true)
  assert.equal(lines.length, 2)
  assert.equal(JSON.parse(lines[1]!).suppressed_polls, 2)

  // State/reason change logs immediately without waiting for interval.
  clock += 1_000
  assert.equal(logger.recordPending(
    { status: 'stopped', unresolved_execution_ids: [], participants: [] },
    { host: { recovery: { status: 'pending', operations: [{ operation_id: 'src-1' }] } } },
  ), true)
  assert.equal(lines.length, 3)
  assert.deepEqual(JSON.parse(lines[2]!), {
    status: 'pending',
    subsystem: 'participant_shutdown',
    operation_id: 'shutdown-op-1',
    participants_status: 'stopped',
    recovery_status: 'pending',
    pending_recovery_operations: 1,
    unresolved_count: 0,
    unresolved_execution_ids: [],
    stop_checks: [],
  })

  // Caught errors log structured safe projections without leaking raw messages and deduplicate repeats.
  clock += 1_000
  assert.equal(logger.recordError(new Error('PRIVATE_SECRET_PATH /tmp/secret')), true)
  assert.equal(logger.recordError(new Error('ANOTHER_PRIVATE_MESSAGE')), false)
  assert.equal(lines.length, 4)
  assert.doesNotMatch(lines[3]!, /PRIVATE_SECRET_PATH/)
  assert.deepEqual(JSON.parse(lines[3]!), {
    status: 'error',
    subsystem: 'participant_shutdown',
    operation_id: 'shutdown-op-1',
    failure: { error_class: 'Error', outcome: 'unresolved', execution_id: 'exec-1', site: 'pause_execution' },
    error: { type: 'Error' },
  })

  // Bounds large unresolved sets to 32 while reporting exact unresolved_count.
  const closeLines: string[] = []
  const closeLogger = createShutdownWaitDiagnosticLogger({
    subsystem: 'participant_close_wait',
    operationId: null,
    write: line => { closeLines.push(line) },
    now: () => 0,
  })
  const manyIds = Array.from({ length: 40 }, (_, idx) => `exec-${String(idx).padStart(2, '0')}`)
  assert.equal(closeLogger.recordPending({
    status: 'pending',
    unresolved_execution_ids: manyIds,
    participants: manyIds.map(id => ({ execution_id: id, stop_check: 'participant_stop_not_established' })),
  }, statusReady), true)
  const bounded = JSON.parse(closeLines[0]!)
  assert.equal(bounded.subsystem, 'participant_close_wait')
  assert.equal(bounded.unresolved_count, 40)
  assert.equal(bounded.unresolved_execution_ids.length, 32)
  assert.equal(bounded.stop_checks.length, 32)
})

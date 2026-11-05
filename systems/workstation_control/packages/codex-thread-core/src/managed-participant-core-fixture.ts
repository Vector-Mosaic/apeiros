/** Opt-in real installed Core composition for the existing native fixture.
 * Authored choices remain test inputs; permissions, persistence and native
 * identity readbacks use the actual Host bridge. No production package imports
 * this helper and no provider/model or formal Attempt claim follows. */
import assert from 'node:assert/strict'
import { execFile } from 'node:child_process'
import fs from 'node:fs'
import path from 'node:path'
import { promisify } from 'node:util'
import { pathToFileURL } from 'node:url'

type Value = Record<string, any>
type Binding = { participantId: string; executionId: string; nativeThreadId: string }
const execute = promisify(execFile)

export async function prepareNativeCoreFixture(options: {
  repo: string; root: string; native: string; codexHome: string
}): Promise<NativeCoreFixture | null> {
  const commit = process.env.RH_MANAGED_NATIVE_CORE_SOURCE_COMMIT
  const python = process.env.RH_MANAGED_NATIVE_CORE_PYTHON
  if (commit === undefined && python === undefined) return null
  assert.ok(commit && /^[a-f0-9]{40}$/.test(commit), 'Core fixture requires exact installed product source SHA')
  assert.ok(python && path.isAbsolute(python) && fs.statSync(python).isFile(), 'Core fixture requires exact Python executable')
  const output = path.join(options.root, 'current-core')
  fs.mkdirSync(output)
  const script = path.join(options.repo, 'systems/mathematical_research/packages/research_core/tests/test_native_calculation_core_fixture.py')
  const invoke = async (action: 'prepare' | 'quiesce'): Promise<Value> => {
    const result = await execute(python, [script, action, '--output-root', output, '--source-commit', commit],
      { cwd: options.repo, env: process.env, timeout: 120_000, maxBuffer: 1024 * 1024 })
    return JSON.parse(result.stdout)
  }
  const facts = await invoke('prepare')
  assert.equal(facts.source_commit, commit)
  const module = await import(pathToFileURL(path.join(options.repo,
    'systems/workstation_control/services/rh-mission-host/dist/mission-bridge.js')).href)
  const config = {
    repoRoot: options.repo, releaseSha: commit, missionWorkspaceRoot: facts.workspace_root,
    runtimeDir: path.join(output, 'bridge-runtime'), codexHome: options.codexHome,
    pythonPath: python, codexCliPath: options.native, missionScriptPath: path.join(options.repo, 'scripts/tools/rh_mission.py'),
    projectId: facts.project_id, missionId: facts.mission_id, pollIntervalMs: 25,
    permissionProfileId: 'managed-native-fixture', trustedMcpServerIds: [], trustedAppIds: [],
  }
  const fixture = new NativeCoreFixture(facts, output, () => new module.PythonMissionBridge(config), invoke)
  try { await fixture.admit() }
  catch (error) { await fixture.close(); throw error }
  return fixture
}

export class NativeCoreFixture {
  private bridge: any
  private serial = 0
  private responsibility: string | null = null
  private original: Binding | null = null
  private successor: Binding | null = null
  private authorizationCount = 0
  constructor(readonly facts: Value, private readonly output: string,
    private readonly makeBridge: () => any, private readonly invoke: (action: 'quiesce') => Promise<Value>) {
    this.bridge = makeBridge()
  }
  async admit(): Promise<void> { await this.bridge.admitParticipantRuntime() }
  private async operation(operation: string, input: Value, caller?: Binding): Promise<Value> {
    const outcome = await this.bridge.executeOrganizationOperation({
      operation_id: `native-core-fixture.${++this.serial}`, operation, input,
    }, caller, caller === undefined)
    assert.equal(outcome.status, 'completed')
    return outcome.result
  }
  private async expected(kind: string, id: string): Promise<Value> {
    const value = await this.bridge.readOrganization({ mode: 'read', kind, id })
    assert.equal(value.records.length, 1)
    const row = value.records[0]
    return { expected_revision: row.revision, expected_payload_digest: row.payload_digest }
  }
  async prepareStart(label: 'calculation' | 'successor'): Promise<void> {
    const launch = `native-core.${label}`
    if (label === 'calculation') {
      const result = await this.operation('bootstrap', { participant_id: `participant-${label}`, launch_id: launch,
        mandate: 'Bounded native arithmetic custody commissioning; no mathematical claim.', maintenance_scopes: [] })
      this.responsibility = result.responsibility_id
    } else {
      assert.ok(this.original && this.responsibility)
      await this.operation('prepare_successor', { target_kind: 'responsibility', target_id: this.responsibility,
        ...await this.expected('responsibility', this.responsibility), participant_id: `participant-${label}`,
        launch_id: launch }, this.original)
    }
    const admission = await this.operation('authorize_dispatch', { launch_id: launch,
      ...await this.expected('launch', launch), dispatch_id: `${launch}.dispatch` })
    assert.equal(admission.disposition, 'dispatch')
  }
  async materialized(label: 'calculation' | 'successor', binding: Binding): Promise<void> {
    const result = await this.operation('bind_materialization', { launch_id: `native-core.${label}`,
      dispatch_id: `native-core.${label}.dispatch`, execution_id: binding.executionId, native_thread_id: binding.nativeThreadId })
    assert.equal(result.participant_id, binding.participantId)
    assert.equal(result.execution_id, binding.executionId)
    assert.equal(result.native_thread_id, binding.nativeThreadId)
    await this.reportExecution(binding, 'suspended')
    if (label === 'calculation') this.original = binding
    else {
      assert.ok(this.original && this.responsibility)
      this.successor = binding
      await this.operation('transfer_responsibility', { target_kind: 'responsibility', target_id: this.responsibility,
        ...await this.expected('responsibility', this.responsibility), expected_holder_participant_id: this.original.participantId,
        successor_participant_id: binding.participantId }, this.original)
      await this.assertRetiredDenied()
      await this.authorize(binding, this.original, 'poll')
    }
  }
  async reportExecution(binding: Binding, state: 'running' | 'suspended' | 'stopped'): Promise<void> {
    await this.operation('report_execution', { participant_id: binding.participantId, execution_id: binding.executionId,
      native_thread_id: binding.nativeThreadId, execution_state: state })
  }
  async authorize(caller: Binding, target: Binding, action: string): Promise<void> {
    const result = await this.bridge.readOrganization({ mode: 'authorize_execution_control',
      id: target.participantId, action }, caller)
    assert.equal(result.mission_id, this.facts.mission_id)
    for (const [key, value] of Object.entries({ target_participant_id: target.participantId,
      target_execution_id: target.executionId, target_native_thread_id: target.nativeThreadId, action })) {
      assert.equal(result.authorization[key], value)
    }
    this.authorizationCount++
  }
  async delivery(caller: Binding, original: Binding): Promise<void> {
    await this.authorize(caller, original, 'poll')
    await this.authorize(caller, caller, 'write')
  }
  private async assertRetiredDenied(): Promise<void> {
    assert.ok(this.original && this.successor)
    await assert.rejects(() => this.authorize(this.original!, this.successor!, 'interrupt'),
      (error: unknown) => error instanceof Error && 'ownerErrors' in error &&
        Array.isArray(error.ownerErrors) && error.ownerErrors.some((item: Value) =>
          item.code === 'invalid_invocation' && item.message === 'participant has no active or preparatory authority'))
  }
  async verifyColdReadback(): Promise<void> {
    assert.ok(this.successor && this.original && this.responsibility)
    await this.bridge.close()
    this.bridge = this.makeBridge()
    const value = await this.bridge.readOrganization({ mode: 'read', kind: 'responsibility', id: this.responsibility })
    assert.equal(value.records[0].document.current_holder_participant_id, this.successor.participantId)
    await this.authorize(this.successor, this.original, 'poll')
    await this.assertRetiredDenied()
    fs.writeFileSync(path.join(this.output, 'joined-core-report.json'), JSON.stringify({
      status: 'passed', scope: 'real Core permission/native finite-operation join', ...this.facts,
      original: this.original, successor: this.successor, authorizationCount: this.authorizationCount,
      retired_controller_denied: true, fresh_bridge_readback: true,
      calculation_support: 'explicit fixed-program fixture witness; no production admission claim',
      provider_choices: 'scripted credentialless loopback fixture', formal_attempt_qualified: false,
      scientific_claim: 'none',
    }, null, 2) + '\n')
  }
  async close(releaseWriter = true): Promise<void> {
    await this.bridge.close()
    if (releaseWriter) await this.invoke('quiesce')
  }
}

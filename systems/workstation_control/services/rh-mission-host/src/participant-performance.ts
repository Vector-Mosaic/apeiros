/**
 * Explicit staging replay driven by participant-process.test. No existing
 * workspace, live participant, model, credentials, or external data. The
 * boundary controls arrival times and native acknowledgement. Outer FIFO
 * delay is a workload property. Host and bridge stages come only from the
 * real process's committed observations.
 */
import assert from 'node:assert/strict'
import { randomUUID } from 'node:crypto'
import type test from 'node:test'
import type { GoalEpochOperationContext, ManagedParticipantRequest } from '../../../packages/codex-thread-core/dist/index.js'
import { PythonMissionBridge, type JsonObject } from './mission-bridge.js'
import type { ParticipantBoundaryCallbacks } from './participant-host.js'
import { readRhObservationRows, readRhObservationContent } from './observation-store.js'

interface Replay {
  context: test.TestContext
  variant: 'baseline' | 'candidate'
  runtimeDir: string
  missionId: string
  incarnation: string
  participant(index: number): {
    executionId: string
    threadId: string
    mode: ManagedParticipantRequest['mode']
    callbacks: ParticipantBoundaryCallbacks
  }
  messages: ReadonlyMap<string, string>
  restart(): Promise<void>
  awaitObservationDrain(): Promise<void>
}
type Request = { actor: number; tool: string; input: JsonObject; callId: string; kind: string }
type Sample = {
  kind: string; turnId: string; threadId: string; executionId: string; callId: string
  started: number; dispatched: number; ended: number; bytes: number; pages: number; success: boolean
  stages: Record<string, number>
}
function object(value: unknown): JsonObject {
  assert.ok(typeof value === 'object' && value !== null && !Array.isArray(value))
  return value as JsonObject
}
const round = (value: number) => Math.round(value * 1000) / 1000

function statistics(values: number[]) {
  values.sort((a, b) => a - b)
  const n = values.length
  assert.ok(n)
  return { n, median: round((values[Math.floor((n - 1) / 2)]! + values[Math.floor(n / 2)]!) / 2),
    p95: round(values[Math.ceil(n * 0.95) - 1]!), max: round(values[n - 1]!) }
}

function activity(rows: Sample[]) {
  // Union, not the sum of the concurrent per-call durations. Every arrival
  // has a dependent reader in this replay. Live workers can have other work.
  const times = rows.flatMap(r => [[r.started, 1], [r.ended, -1]] as const)
    .sort((a, b) => a[0] - b[0] || a[1] - b[1])
  let active = 0, peak = 0, union = 0, previous = times[0]![0]
  for (const [time, change] of times) {
    if (active > 0) union += time - previous
    active += change
    peak = Math.max(peak, active)
    previous = time
  }
  assert.equal(active, 0)
  return { peak_outstanding: peak, blocked_union_ms: round(union) }
}

function summary(rows: Sample[]) {
  const start = Math.min(...rows.map(r => r.started)), lastArrival = Math.max(...rows.map(r => r.started))
  const end = Math.max(...rows.map(r => r.ended))
  const groups = <T>(keys: string[], select: (row: Sample) => string, calculate: (group: Sample[]) => T) =>
    Object.fromEntries([...new Set(keys)].map(key => [key, calculate(rows.filter(r => select(r) === key))]))
  const byKind = groups(rows.map(r => r.kind), r => r.kind, samples => {
    const fields = new Set(samples.flatMap(r => Object.keys(r.stages)))
    return {
      successful: samples.filter(r => r.success).length, failed: samples.filter(r => !r.success).length,
      response_bytes: statistics(samples.map(r => r.bytes)), additional_pages: samples.reduce((n, r) => n + r.pages, 0),
      elapsed_ms: statistics(samples.map(r => r.ended - r.started)),
      fixture_admission_ms: statistics(samples.map(r => r.dispatched - r.started)),
      dispatch_through_response_ms: statistics(samples.map(r => r.ended - r.dispatched)),
      inclusive_ms: Object.fromEntries([...fields].sort().map(k =>
        [k, statistics(samples.flatMap(r => r.stages[k] === undefined ? [] : [r.stages[k]!]))])),
    }
  })
  const byTurn = groups(rows.map(r => r.turnId), r => r.turnId, activity)
  return {
    calls: rows.length, ...activity(rows), elapsed_ms: round(end - start), drain_after_last_arrival_ms: round(end - lastArrival),
    elapsed_per_call_ms: statistics(rows.map(r => r.ended - r.started)),
    successful_per_second: round(rows.filter(r => r.success).length * 1000 / (end - start)),
    dependent_turn_union_ms: statistics(Object.values(byTurn).map(group => group.blocked_union_ms)), by_kind: byKind,
  }
}

async function joinTimings(env: Replay, samples: Sample[]) {
  const expected = new Map(samples.map(r => [r.callId, r]))
  assert.equal(expected.size, samples.length)
  let after = 0
  for (;;) {
    const batch = await readRhObservationRows(env.runtimeDir, env.incarnation, after, 1000)
    assert.equal(batch.expired, false)
    assert.equal(batch.manifest.clean_shutdown, true)
    for (const row of batch.observations) {
      const source = row.source_method === 'rh_mission/owner_operation_timing' ? 'owner'
        : row.source_method === 'rh_mission/participant_operation_timing' ? 'host' : null
      if (!source) continue
      const id = row.identity, sample = expected.get(id.operation_id ?? '')
      if (!sample) continue
      assert.deepEqual([row.incarnation, id.mission_id, id.epoch_id, id.thread_id, id.root_thread_id, id.turn_id],
        [env.incarnation, env.missionId, sample.executionId, sample.threadId, sample.threadId, sample.turnId])
      const parts: string[] = []
      for (const handle of row.content) {
        assert.equal(handle.field, 'result')
        const part = await readRhObservationContent(env.runtimeDir, handle)
        assert.equal(part.has_more, false)
        parts.push(part.text)
      }
      const stages = object(object(JSON.parse(parts.join('')))[source + '_stage_timings'])
      for (const [key, stage] of Object.entries(stages)) {
        const value = object(stage).wall_inclusive_seconds
        assert.ok(typeof value === 'number' && Number.isFinite(value) && value >= 0)
        const name: string = source + '.' + key
        assert.equal(sample.stages[name], undefined, 'duplicate timing for one invocation')
        sample.stages[name] = value * 1000
      }
    }
    if (batch.observations.length < 1000) break
    after = batch.observations.at(-1)!.sequence
  }
  for (const r of samples) {
    const requireStages = (...names: string[]) => {
      for (const name of names) assert.ok(r.stages[name] !== undefined, 'missing ' + name + ' timing for ' + r.kind)
    }
    if (r.kind.startsWith('save_')) requireStages('owner.bridge_dispatch', 'owner.semantic_dispatch')
    if (env.variant === 'candidate') {
      requireStages('host.host_total', 'host.response_delivery')
      if (r.kind.startsWith('save_')) requireStages('host.writer_queue', 'host.bridge_call')
      if (r.kind.startsWith('read_')) requireStages('host.research_read', 'host.bridge_call',
        'owner.bridge_dispatch', 'owner.semantic_dispatch', 'owner.research_snapshot',
        'owner.read_snapshot_open', 'owner.read_snapshot_held',
        'owner.read_authority', 'owner.read_selection', 'owner.read_records')
      if (r.kind.startsWith('send_')) requireStages('host.communication_queue', 'host.communication_authorize',
        'host.communication_store', 'host.delivery_resolve', 'host.delivery_prepare', 'host.delivery_present')
    }
  }
}

function request(actor: number, kind: string, tool: string, input: JsonObject): Request {
  return { actor, tool, input, kind, callId: randomUUID() }
}

export async function replayPerformance(env: Replay) {
  // Model one FIFO per participant at the controlled boundary. The actual
  // Host classifies reads and performs admission, preflight, custody, writer
  // sequencing, bridge calls, publication, page production and delivery.
  const pending = new Map<number, Promise<void>>()
  const measurements = new Map<string, Sample[]>()
  const print = (data: JsonObject) => console.log('participant_replay ' + JSON.stringify({ variant: env.variant, ...data }))
  async function dispatch(req: Request, turnId: string, samples?: Sample[]) {
    const { executionId, threadId, mode, callbacks } = env.participant(req.actor)
    const context = { signal: new AbortController().signal, rootThreadId: threadId, callerThreadId: threadId,
      parentThreadId: null, depth: 0, turnId, status: 'root', grantId: null, assignmentId: null,
      executionId, mode } as GoalEpochOperationContext
    const call = { threadId, turnId, callId: req.callId, namespace: null, tool: req.tool, arguments: req.input }
    const started = performance.now()
    const independent = callbacks.isIndependentDynamicToolRead(call, context)
    const preflight = independent ? null : callbacks.preflightDynamicToolCall?.(call, context)
    let dispatched = started
    const execute = async () => {
      dispatched = performance.now()
      return (await preflight) ?? callbacks.onDynamicToolCall(call, context)
    }
    const result = independent ? execute() : (pending.get(req.actor) ?? Promise.resolve()).then(execute)
    if (!independent) pending.set(req.actor, result.then(() => undefined, () => undefined))
    const output = await result
    assert.equal(output.contentItems.length, 1)
    let text = output.contentItems[0]!.text, body = object(JSON.parse(text)), pages = 0
    if (body.transport === 'host_private_json_pages') {
      const handle = body.handle
      const chunks: string[] = []
      let offset = 0
      for (;;) {
        assert.equal(body.handle, handle)
        assert.equal(body.offset, offset)
        assert.ok(typeof body.content === 'string')
        chunks.push(body.content)
        if (body.complete === true) break
        assert.ok(typeof body.next_offset === 'number' && body.next_offset > offset)
        offset = body.next_offset
        const page = await callbacks.onDynamicToolCall({ ...call, tool: 'rh_mission_page', callId: randomUUID(),
          arguments: { handle, offset } }, context)
        assert.equal(page.success, true)
        body = object(JSON.parse(page.contentItems[0]!.text))
        pages++
      }
      text = chunks.join('')
      body = object(JSON.parse(text))
    }
    samples?.push({ executionId, threadId, turnId, callId: req.callId, kind: req.kind, success: output.success,
      started, dispatched, ended: performance.now(), bytes: Buffer.byteLength(text), pages, stages: {} })
    return { success: output.success, body }
  }
  const required = async (req: Request, turn: string, samples?: Sample[]) => {
    const { success, body } = await dispatch(req, turn, samples)
    assert.equal(success, true, req.kind + ' failed ' + JSON.stringify(body.error ?? body.status))
    return body
  }
  const contextSave = (actor: number, name: string, subject: string, sources: string[], revision?: number) =>
    request(actor, 'save_context', 'rh_mission', { operation: 'record_context', input: {
      context_id: 'context:' + name, subject, question: 'Which finite cases are covered by the staging sample?',
      material: sources.map(id => ({ id, why: 'Fixed source of the finite comparison.' })),
      restricted_uses: ['Staging records only.'], ...(revision ? { base_revision: revision } : {}),
    } })
  const read = (actor: number, ids: string[], kind = 'read_small') =>
    request(actor, kind, 'rh_mission_research_read', { mode: 'retrieve',
      selection: { mode: 'read', ids, purpose: 'Verify every selected exact revision in the isolated sample.' } })
  const items = (body: JsonObject) => {
    const rows = object(body.result).items
    assert.ok(Array.isArray(rows))
    return rows.map(object)
  }
  const checkedRead = async (req: Request, turn: string, samples?: Sample[]) => {
    const rows = items(await required(req, turn, samples))
    assert.deepEqual(rows.map(row => row.requested_id), object(req.input.selection).ids)
    assert.deepEqual(rows.map(row => row.id), object(req.input.selection).ids)
    assert.ok(rows.every(row => typeof row.readable_content === 'string'))
    if (req.kind === 'read_large') {
      const received = object(JSON.parse(String(rows[0]!.readable_content))).exact_statement
      assert.ok(received === object(large.input.input).exact_statement, 'lost or changed a byte of the large statement')
    }
    return rows
  }
  const revisionOf = (body: JsonObject) => {
    assert.equal(body.status, 'completed')
    const revision = object(body.result).revision
    assert.ok(typeof revision === 'number' && Number.isSafeInteger(revision) && revision > 0)
    return revision
  }
  const mission = ['mission:' + env.missionId]
  const seed = (revision: number, subject = 'Source revision ' + (revision + 1), actor = 0) =>
    contextSave(actor, 'replay-origin', subject, mission, revision)
  const first = 'context:replay-origin@1'
  assert.equal(revisionOf(await required(seed(0), 'create')), 1)
  const pinned = await checkedRead(read(1, [first]), 'before')
  const history = ['context:replay-origin@1']
  for (let revision = 1; revision < 16; ++revision) {
    const next = revisionOf(await required(seed(revision), 'revise-' + revision))
    assert.equal(next, revision + 1)
    history.push('context:replay-origin@' + next)
  }
  assert.deepEqual(await checkedRead(read(1, [first]), 'after'), pinned)
  print({ progress: 'retained_history', revisions: history.length })

  // Reuse the same request geometry under serial, single-turn and independent
  // loads. Each context cites both the revised source and its own fresh peer.
  const workload = (scenario: string, n: number, actor: number) => {
    const name = 'replay-' + scenario + '-' + n
    if (n % 3 === 0) return request(actor, 'save_evidence', 'rh_mission', { operation: 'interpret_material', input: {
      evidence_id: 'evidence:' + name, interpretation: 'The finite fixture output is zero.', scope: 'One synthetic sample.',
      strength: 'exact_finite_identity', significance: 'Finite staging comparison.', limitations: [],
      capture_scopes: [{ adopted_root_material: { channel: 'shell', content: '0' },
        exact_scope: 'The complete fixture output.', coverage: 'complete_artifact' }],
    } })
    if (n % 3 === 1) return request(actor, 'save_candidate', 'rh_mission', { operation: 'record_candidate', input: {
      candidate_id: 'candidate:' + name, proposal_kind: 'lemma', exact_statement: 'Finite staging comparison ' + name,
      standing: { status: 'open', basis: 'An unverified finite fixture.' },
    } })
    const save = contextSave(actor, name, 'Finite comparison ' + name, ['context:replay-origin', 'candidate:replay-' + scenario + '-' + (n - 1)])
    object(save.input.input).historical_advisory = {
      assignment_mode: 'lifecycle_historian', search_lens: 'Compare the exact history with the fresh source.',
      source_families: ['contexts'], historical_references: [1, 5, 9, 13].map(revision => ({
        id: 'context:replay-origin', revision, why: 'Retain the original comparison at this cut.',
      })), untrusted_material_locators: [], known_omissions: [], coverage_limits: ['Selected fixture revisions only.'],
    }
    return save
  }
  const large = request(2, 'save_candidate', 'rh_mission', { operation: 'record_candidate', input: {
    candidate_id: 'candidate:replay-large', proposal_kind: 'lemma',
    exact_statement: 'Staging payload ' + 'Qα'.repeat(200_000), standing: { status: 'open', basis: 'Transport fixture.' },
  } })
  await required(large, 'large')
  const checkedSave = async (req: Request, turn: string, samples: Sample[]) => {
    const body = await required(req, turn, samples)
    assert.equal(body.status, 'completed')
    if (req.kind === 'save_context') assert.equal(revisionOf(body), 1)
  }
  const send = (n: number) => request(1, n % 2 ? 'send_large' : 'send_small', 'rh_mission_message', {
    operation: 'send', operation_id: 'fixture-message-' + n, target: { kind: 'responsibility', id: env.missionId + '.role1' },
    body: 'Finite comparison ' + n + '. ' + 'α'.repeat(n % 2 ? 16384 : 8), attention: 'next_input', references: [],
  })
  const checkedSend = async (req: Request, turn: string, samples: Sample[]) => {
    const response = await required(req, turn, samples)
    assert.equal(response.replay, false)
    const row = object(response.communication)
    assert.equal(row.body, req.input.body)
    assert.equal(env.messages.get(String(row.message_id)), req.input.body)
  }

  for (const scenario of ['quiet', 'burst', 'independent', 'serial_mixed', 'mixed']) {
    const samples: Sample[] = []
    measurements.set(scenario, samples)
    const tasks: Promise<unknown>[] = []
    for (let n = 0; n < 18; ++n) {
      // The adjacent candidate and context always use one ordered lane.
      const actor = scenario === 'quiet' || scenario === 'burst' ? 2 : Math.floor(n / 3) % 3
      const turn = scenario + '-' + actor + (scenario === 'quiet' ? '-' + n : '')
      const task = checkedSave(workload(scenario, n, actor), turn, samples)
      if (scenario === 'quiet' || scenario === 'serial_mixed') await task
      else tasks.push(task)
      if ((scenario === 'mixed' || scenario === 'serial_mixed') && n % 3 === 0) {
        const index = Math.floor(n / 3)
        const smallRead = read(2, [first]), largeRead = read(0, ['candidate:replay-large@1'], 'read_large')
        if (scenario === 'serial_mixed') {
          await checkedRead(smallRead, 'serial_mixed-2', samples)
          await checkedRead(largeRead, 'serial_mixed-0', samples)
          await checkedSend(send(index + 6), 'serial_mixed-1', samples)
        } else {
          tasks.push(checkedRead(smallRead, 'mixed-2', samples))
          tasks.push(checkedRead(largeRead, 'mixed-0', samples))
          tasks.push(checkedSend(send(index), 'mixed-1', samples))
        }
      }
    }
    const complete = await Promise.allSettled(tasks)
    for (const result of complete) if (result.status === 'rejected') throw result.reason
    print({ progress: scenario, calls: samples.length, ...activity(samples) })
  }

  // Two real authorities prepare edits on the same base. A stale update
  // must fail without moving the head or corrupting an older exact read.
  const race = [seed(16, 'First competing revision.', 0), seed(16, 'Second competing revision.', 2)]
  const edits = await Promise.all(race.map((req, n) => dispatch(req, 'race-' + n)))
  assert.equal(edits.filter(e => e.success).length, 1)
  const winner = edits.findIndex(e => e.success)
  assert.equal(revisionOf(edits[winner]!.body), 17)
  assert.match(String(object(edits[1 - winner]!.body.error).message), /base_revision/)
  const invalid = await dispatch(request(1, 'invalid_send', 'rh_mission_message', { operation: 'send' }), 'invalid')
  assert.equal(invalid.success, false)
  assert.equal(object(invalid.body.error).code, 'participant_message_send_invalid')
  const savedMessageCount = env.messages.size
  assert.equal(savedMessageCount, 12)
  const originalHead = await checkedRead(read(1, ['context:replay-origin@17']), 'head')
  const verifyHead = async () => {
    const rows = items(await required(read(1, ['context:replay-origin']), 'current'))
    assert.deepEqual(rows.map(row => row.requested_id), ['context:replay-origin'])
    const resolved = (items: JsonObject[]) => items.map(({ requested_id: _, ...document }) => document)
    assert.deepEqual(resolved(rows), resolved(originalHead))
  }
  await verifyHead()

  // Inject one failure *after* a real commit and *before* the Host sees a
  // result. Only the reply is lost. Check both the Host's uncertain receipt
  // and the journal returned by the separate recovery owner on restart.
  const lost = contextSave(0, 'replay-fault', 'Committed before the transport fault.', mission)
  const semantic = PythonMissionBridge.prototype.executeParticipantSemanticOperation
  let dispatches = 0, committed = 0
  const intercept = env.context.mock.method(PythonMissionBridge.prototype, 'executeParticipantSemanticOperation',
    async function (this: PythonMissionBridge, ...args: Parameters<typeof semantic>) {
      const req = object(args[0])
      if (req.operation !== 'record_context' || object(req.input).context_id !== 'context:replay-fault') return semantic.apply(this, args)
      dispatches++
      const response = await semantic.apply(this, args)
      if (response.status !== 'completed') return response
      committed++
      throw new Error('Staging fault after the original Context commit')
    })
  const uncertain = await dispatch(lost, 'lost')
  assert.equal(uncertain.success, false)
  assert.equal(uncertain.body.status, 'not_confirmed')
  assert.equal(committed, 1)
  await env.restart()
  assert.deepEqual(await dispatch(lost, 'lost'), uncertain)
  intercept.mock.restore()
  assert.equal(dispatches, 1)
  const recovery = await required(request(0, 'recover', 'rh_mission_organization', {
    operation: 'original_operation', input: { operation_id: uncertain.body.operation_id },
  }), 'recover')
  assert.equal(recovery.state, 'effects_recorded')
  assert.equal(recovery.original_success, false)
  assert.equal(recovery.may_reexecute_original_request, false)
  assert.ok(Array.isArray(recovery.effects) && recovery.effects.length === 1)
  const recovered = items(await required(read(1, ['context:replay-fault']), 'fault-head'))
  assert.deepEqual(recovered.map(row => row.id), ['context:replay-fault@1'])
  // The successful Host receipt and message also deduplicate independently.
  assert.deepEqual(await dispatch(race[winner]!, 'race-' + winner), edits[winner])
  const resent = await required(send(1), 'resent')
  assert.equal(resent.replay, true)
  assert.equal(env.messages.size, savedMessageCount)
  await verifyHead()
  assert.deepEqual(await checkedRead(read(1, [first]), 'oldest'), pinned)
  await checkedRead(read(1, ['candidate:replay-large@1'], 'read_large'), 'large-after-restart')
  for (const group of [history.slice(0, 8), history.slice(8)]) await checkedRead(read(1, group), 'history')
  await env.awaitObservationDrain()
  await joinTimings(env, [...measurements.values()].flat())
  for (const [scenario, rows] of measurements) print({ scenario, ...summary(rows) })
  print({ recovery: 'verified', historical_revisions: history.length, race_commits: 1,
    dropped_replies: committed, recovered_effects: recovery.effects.length, messages: env.messages.size })
}

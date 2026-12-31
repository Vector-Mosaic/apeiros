import assert from 'node:assert/strict'
import fs from 'node:fs/promises'
import os from 'node:os'
import path from 'node:path'
import test from 'node:test'
import { runInNewContext } from 'node:vm'
import { ParticipantInspection, type ParticipantInspectionExecution, type ParticipantInspectionOwners,
  type ParticipantObservationReader, participantInspectionUsage } from './participant-inspection.js'
import type { ParticipantCaller } from './participant-communications.js'
import { ParticipantResultCustody, PARTICIPANT_RESULT_PAGE_BYTES } from './participant-results.js'
import { ParticipantTimings } from './participant-timing.js'
import { retainedOpening } from './participant-exposure.js'

const caller: ParticipantCaller = { participantId: 'role1', executionId: 'role1-execution', nativeThreadId: 'role1-thread' }
const target = { kind: 'responsibility', id: 'investigation-A' }
const execution: ParticipantInspectionExecution = { participantId: 'researcher', executionId: 'researcher-execution',
  nativeThreadId: 'researcher-thread', responsibilityId: 'investigation-A', assignmentId: 'assignment-A',
  observation: { selection: { mission_id: 'mission', epoch_id: null, root_thread_id: 'researcher-thread', incarnation: 'incarnation' },
    authorizedThreadIds: ['researcher-thread'] } }

async function fixture(t: { after(fn: () => Promise<void>): void }) {
  const directory = await fs.mkdtemp(path.join(os.tmpdir(), 'rh-participant-inspect-'))
  t.after(() => fs.rm(directory, { recursive: true, force: true }))
  let authorized = [execution]
  let items: Array<{ turnId: string; item: unknown }> = []
  let next: string | null = null
  const reads: Array<{ source: unknown; request: unknown }> = []
  const nativeReads: unknown[] = []
  const authorizations: unknown[] = []
  const owners: ParticipantInspectionOwners = {
    authorize: async (_caller, selectedTarget, selection) => {
      authorizations.push({ target: selectedTarget, selection })
      return { organization: { current_holder_participant_id: 'successor', original_creator: 'predecessor' }, executions: authorized }
    },
    listNativeItems: async (selected, options) => { nativeReads.push({ selected, options }); return { data: items, nextCursor: next } },
  }
  const reader: ParticipantObservationReader = { read: async (source, request) => { reads.push({ source, request }); return { ok: true, page: { coverage: 'explicit' } } } }
  return { directory, instance: new ParticipantInspection(directory, owners, reader), owners, reader, reads, nativeReads, authorizations,
    setItems: (value: typeof items, nextCursor: string | null = null) => { items = value; next = nextCursor },
    setAuthorized: (value: ParticipantInspectionExecution[]) => { authorized = value } }
}

test('authorized inspection retains historical decisions without reviving them or exposing continuation contents', async t => {
  const usage = participantInspectionUsage()
  assert.match(JSON.stringify(usage.operations), /Past choices cannot suspend current research/)
  assert.doesNotMatch(JSON.stringify(usage.operations), /voluntarily waiting/)
  const f = await fixture(t)
  const continuation = { state: 'waiting' as const, phase: 'running' as const, updatedAt: '2026-12-01T02:03:04Z',
    authoredReason: 'The comparison was requested.', pending: { text: 'private-prompt' }, decision: { operationId: 'private-operation' } }
  f.setAuthorized([{ ...execution, continuation }])
  const inspect = () => f.instance.execute({ operation: 'organization', target }, caller)
  const result = await inspect()
  const rows = result.executions as Array<Record<string, unknown>>
  assert.deepEqual(rows[0]!.continuation, { state: 'waiting', phase: 'running', updated_at: continuation.updatedAt,
    author_reason: continuation.authoredReason })
  assert.doesNotMatch(JSON.stringify(result), /private-prompt|private-operation/)
  f.setAuthorized([])
  assert.deepEqual((await inspect()).executions, [])
  assert.equal(f.authorizations.length, 2)
  assert.equal(f.nativeReads.length, 0)
})

test('an opening is a bound envelope, distinct from later inputs and expressed comparisons', async t => {
  const f = await fixture(t)
  const launchId = 'fresh'
  const continuity = {
    schema_version: 'workstation_control.rh_participant_continuity.v1',
    participant_id: execution.participantId, execution_id: execution.executionId, launch_id: launchId, launch_purpose: 'initial',
    initial_context_origin: 'explicit', requested_initial_context: 'formulate_first', initial_context: 'formulate_first',
    opening_preview_match: true, target_revision: 1, observed_project_commit: 72,
  }
  const owner = {
    ...execution, launchId, openingPortions: [],
    request: { initialContextText: JSON.stringify({ participant_continuity: continuity,
      assignment: { instructions: 'PRIVATE', initial_context: 'inherited' } }) },
  }
  const opening = retainedOpening(owner)
  assert.ok(opening)
  const expected = { launch_purpose: 'initial', requested: 'formulate_first', initial: 'formulate_first', selection_origin: 'explicit',
    preview_match: true, target_revision: 1, project_commit: 72, carrier: 'assignment', portions: 0 }
  assert.deepEqual(opening, expected)
  assert.equal(retainedOpening({ ...owner, participantId: 'different' }), null)
  assert.equal(retainedOpening({ ...owner, executionId: 'different' }), null)
  assert.equal(retainedOpening({ ...owner, nativeThreadId: null }), null)
  assert.equal(retainedOpening({ ...owner, request: { initialContextText: 'unknown\n' + owner.request.initialContextText } }), null)
  const old = { ...continuity, launch_purpose: undefined, initial_context: undefined, initial_context_origin: undefined,
    requested_initial_context: undefined, opening_preview_match: undefined }
  const legacy = retainedOpening({ ...owner, request: { initialContextText: JSON.stringify({ participant_continuity: old }) } })
  assert.equal(legacy?.initial, 'unknown')
  assert.equal(legacy?.launch_purpose, 'unknown')
  assert.equal(legacy?.selection_origin, 'unknown')
  assert.equal(legacy?.preview_match, null)
  const retained = { ...opening, instructions: 'PRIVATE', extra: { handle: 'PRIVATE' } }
  f.setAuthorized([{ ...execution, opening: retained }])
  const inspect = async () => {
    const page = await f.instance.execute({ operation: 'organization', target }, caller)
    assert.doesNotMatch(JSON.stringify(page), /PRIVATE/)
    return (page.executions as Array<Record<string, unknown>>)[0]?.opening
  }
  const visible = { source: 'retained_request', ...expected,
    brief_read: { operation: 'read', input: { kind: 'assignment', id: execution.assignmentId, revision: 1 } } }
  assert.deepEqual(await inspect(), visible)
  assert.equal(f.nativeReads.length + f.reads.length, 0)
  const before = 'The obstruction may be local.'
  const after = 'We assumed the same estimate.'
  f.setItems([
    { turnId: 'one', item: { type: 'agentMessage', id: 'first', text: before } },
    { turnId: 'two', item: { type: 'dynamicToolCall', id: 'compare', tool: 'rh_mission', status: 'completed',
      arguments: { operation: 'orient', input: {} }, success: true, contentItems: [{ type: 'inputText', text: 'Later account.' }] } },
    { turnId: 'two', item: { type: 'agentMessage', id: 'later', text: after } },
  ])
  const history = await f.instance.execute({ operation: 'history', target, execution_id: execution.executionId, direction: 'asc' }, caller)
  const rows = history.rows as Array<{ item_id: string; content: Array<{ handle: string }> }>
  assert.deepEqual(rows.map(row => row.item_id), ['first', 'compare', 'later'])
  const read = (i: number) => f.instance.execute({ operation: 'history_content', target, handle: rows[i].content[0].handle }, caller)
  assert.equal((await read(0)).text, before)
  assert.equal((await read(2)).text, after)
  assert.deepEqual(await inspect(), visible)
  f.setAuthorized([])
  assert.equal(await inspect(), undefined)
  await assert.rejects(read(0), /not_authorized/)
})

test('diagnostic reader receives only freshly authorized execution scope, never model paths', async (t) => {
  const f = await fixture(t)
  const timings = new ParticipantTimings()
  await f.instance.execute({ operation: 'activity', target, execution_id: execution.executionId, limit: 20 }, caller, timings)
  assert.deepEqual(f.reads[0].source, execution.observation)
  assert.equal(timings.snapshot().inspection_authorize?.calls, 1)
  assert.equal(timings.snapshot().inspection_observation?.calls, 1)
  await assert.rejects(f.instance.execute({ operation: 'activity', target, execution_id: execution.executionId, runtime_dir: '/other' }, caller), /request_invalid/)
  await assert.rejects(f.instance.execute({ operation: 'activity', target, execution_id: 'another-execution' }, caller), /not_authorized/)
  assert.equal(f.reads.length, 1)
})

test('retained history projects expressed originals and excludes hidden reasoning', async (t) => {
  const f = await fixture(t)
  f.setItems([{ turnId: 'turn', item: { type: 'reasoning', id: 'secret', summary: ['PRIVATE_REASONING'] } },
    { turnId: 'turn', item: { type: 'agentMessage', id: 'answer', text: 'The lemma is conditional on G.' } }])
  const timings = new ParticipantTimings()
  const page = await f.instance.execute({ operation: 'history', target, execution_id: execution.executionId }, caller, timings)
  assert.equal(timings.snapshot().inspection_native?.calls, 1)
  assert.equal(timings.snapshot().inspection_content?.calls, 1)
  assert.equal(timings.snapshot().inspection_observation, undefined)
  assert.equal(page.excluded_reasoning_items, 1)
  assert.ok(!JSON.stringify(page).includes('PRIVATE_REASONING'))
  const rows = page.rows as Array<{ content: Array<{ handle: string }> }>
  const handle = rows.find((row) => row.content?.length)?.content[0].handle
  assert.ok(handle)
  const body = await f.instance.execute({ operation: 'history_content', target, handle }, caller)
  assert.equal(body.text, 'The lemma is conditional on G.')
  assert.equal(body.item_id, 'answer')
  assert.match(String(body.meaning), /not current scientific status/)
})

test('successor obtains a fresh authorized view of retained original, and revoked source access fails', async (t) => {
  const f = await fixture(t)
  f.setItems([{ turnId: 'turn', item: { type: 'agentMessage', id: 'original', text: 'Original claim, later corrected.' } }])
  const page = await f.instance.execute({ operation: 'history', target, execution_id: execution.executionId }, caller)
  const handle = (page.rows as Array<{ content: Array<{ handle: string }> }>)[0].content[0].handle
  const restarted = new ParticipantInspection(f.directory, f.owners, f.reader)
  const successor = { participantId: 'new-role1', executionId: 'new-execution', nativeThreadId: 'new-thread' }
  assert.equal((await restarted.execute({ operation: 'history_content', target, handle }, successor)).text, 'Original claim, later corrected.')
  f.setAuthorized([])
  await assert.rejects(restarted.execute({ operation: 'history_content', target, handle }, successor), /not_authorized/)
})

test('native history cursor binds exact source, direction and turn selection', async (t) => {
  const f = await fixture(t)
  f.setItems([], 'native-next')
  const page = await f.instance.execute({ operation: 'history', target, execution_id: execution.executionId, turn_id: 'turn' }, caller)
  await assert.rejects(f.instance.execute({ operation: 'history', target, execution_id: execution.executionId,
    turn_id: 'other-turn', cursor: page.next_cursor }, caller), /scope_mismatch/)
  await assert.rejects(f.instance.execute({ operation: 'history', target, execution_id: execution.executionId,
    turn_id: 'turn', direction: 'desc', cursor: page.next_cursor }, caller), /scope_mismatch/)
  await f.instance.execute({ operation: 'history', target, execution_id: execution.executionId, turn_id: 'turn', cursor: page.next_cursor }, caller)
  assert.equal(f.nativeReads.length, 2)
})

test('content paging preserves UTF-8 boundaries and the original sanitized version', async (t) => {
  const f = await fixture(t)
  f.setItems([{ turnId: 'turn', item: { type: 'agentMessage', id: 'unicode', text: 'a😀bαc' } }])
  const page = await f.instance.execute({ operation: 'history', target, execution_id: execution.executionId }, caller)
  const handle = (page.rows as Array<{ content: Array<{ handle: string }> }>)[0].content[0].handle
  const first = await f.instance.execute({ operation: 'history_content', target, handle, max_bytes: 4 }, caller)
  assert.equal(first.text, 'a')
  assert.equal(first.next_offset_bytes, 1)
  const second = await f.instance.execute({ operation: 'history_content', target, handle, offset_bytes: 1, max_bytes: 4 }, caller)
  assert.equal(second.text, '😀')
  await assert.rejects(f.instance.execute({ operation: 'history_content', target, handle, offset_bytes: 2 }, caller), /utf8_boundary/)
})

test('missing diagnostic custody exposes a history route without pretending no activity occurred', async (t) => {
  const f = await fixture(t)
  const { observation: _observation, ...withoutDiagnostic } = execution
  f.setAuthorized([withoutDiagnostic])
  const result = await f.instance.execute({ operation: 'activity', target, execution_id: execution.executionId }, caller)
  assert.equal(result.available, false)
  assert.match(String(result.alternative), /absence here is not evidence/)
  assert.equal(f.reads.length, 0)
})

test('diagnostic continuation and exact content can select a retained earlier incarnation', async (t) => {
  const f = await fixture(t)
  const old = execution.observation!
  const latest = { ...old, selection: { ...old.selection, incarnation: 'new-incarnation' } }
  f.setAuthorized([{ ...execution, observation: latest, observations: [old, latest] }])
  const cursor = Buffer.from(JSON.stringify({ v: 2, selection: old.selection, sequence: 12, watermark: {}, thread_scope_digest: 'reader-validates-this' }), 'utf8').toString('base64url')
  await f.instance.execute({ operation: 'activity', target, execution_id: execution.executionId, cursor }, caller)
  assert.deepEqual(f.reads[0].source, old)
  await f.instance.execute({ operation: 'content', target, execution_id: execution.executionId, incarnation: old.selection.incarnation,
    content_id: 'exact-original', revision: 1 }, caller)
  assert.deepEqual(f.reads[1].source, old)
  await assert.rejects(f.instance.execute({ operation: 'content', target, execution_id: execution.executionId, content_id: 'exact-original', revision: 1 }, caller), /source_required/)
  await assert.rejects(f.instance.execute({ operation: 'activity', target, execution_id: execution.executionId, cursor,
    incarnation: latest.selection.incarnation }, caller), /scope_mismatch/)
  await assert.rejects(f.instance.execute({ operation: 'snapshot', target, execution_id: execution.executionId,
    incarnation: 'not-authorized' }, caller), /source_not_authorized/)
})

test('new diagnostic sources do not invalidate native history cursors or retained original identity', async (t) => {
  const f = await fixture(t)
  f.setAuthorized([{ ...execution, observations: [execution.observation!] }])
  f.setItems([{ turnId: 'turn', item: { type: 'agentMessage', id: 'unchanged-original', text: 'Original retained mathematics.' } }], 'native-next')
  const first = await f.instance.execute({ operation: 'history', target, execution_id: execution.executionId }, caller)
  const handle = (first.rows as Array<{ content: Array<{ handle: string }> }>)[0].content[0].handle
  const latest = { ...execution.observation!, selection: { ...execution.observation!.selection, incarnation: 'later-incarnation' } }
  f.setAuthorized([{ ...execution, observation: latest, observations: [execution.observation!, latest] }])
  await f.instance.execute({ operation: 'history', target, execution_id: execution.executionId, cursor: first.next_cursor }, caller)
  assert.equal((await f.instance.execute({ operation: 'history_content', target, handle }, caller)).text, 'Original retained mathematics.')
  assert.deepEqual(f.authorizations.at(-1), { target, selection: { executionId: execution.executionId } })
})

test('organization forwards one bounded owner page and exact reads request only their source', async (t) => {
  const f = await fixture(t)
  await f.instance.execute({ operation: 'organization', target, after: ['participant', 'earlier-id'], limit: 7 }, caller)
  assert.deepEqual(f.authorizations, [{ target, selection: { after: ['participant', 'earlier-id'], limit: 7 } }])
  await f.instance.execute({ operation: 'snapshot', target, execution_id: execution.executionId }, caller)
  assert.deepEqual(f.authorizations.at(-1), { target, selection: { executionId: execution.executionId } })
  const usage = participantInspectionUsage()
  assert.deepEqual(Object.keys(usage.operations as object).sort(), ['activity', 'content', 'history', 'history_content', 'organization', 'snapshot'])
})

test('organization usage example shows the selected assignment and its paged members, including absent targets', async t => {
  const f = await fixture(t)
  const pages = new ParticipantResultCustody(f.directory)
  const guide = participantInspectionUsage().operations as { organization: { code_mode: string } }
  const id = 'assignment-A'
  const holder = 'participant-A'
  const members = [{record_kind: 'participant', record_id: holder, revision: 3,
    document: {role: 'researcher', assignment_id: id, responsibility_id: 'investigation-A'}}]
  const after = ['participant', holder]
  const selected = {record_kind: 'assignment', record_id: id, revision: 5,
    document: {instructions: 'Read the bound for this curve.', current_holder_participant_id: holder}}
  const run = async (organization: Record<string, unknown>, executions: ParticipantInspectionExecution[] = []) => {
    const inspector = new ParticipantInspection(f.directory, {...f.owners,
      authorize: async (_caller, destination, selection) => {
        assert.deepEqual(destination, {kind: 'assignment', id})
        assert.deepEqual(selection, {limit: 5})
        return {organization, executions}
      }}, f.reader)
    const output: unknown[] = []
    const tools = {
      rh_mission_inspect: async (request: unknown) => JSON.stringify(await pages.begin(
        await inspector.execute(request, caller), caller, 'example-read')),
      rh_mission_page: async (request: unknown) => JSON.stringify(await pages.read(request, caller)),
    }
    await runInNewContext('(async()=>{\n' + guide.organization.code_mode + '\n})()', {
      tools, assignmentId: id, text: (value: unknown) => output.push(structuredClone(value)),
    })
    assert.equal(output.length, 1)
    return output[0]
  }
  // Keep additional material in the real transport while displaying only selected owner/member fields.
  const shown = await run({state: 'present', target: selected, records: members, next_after: after,
    authorization: {fixture: 'å'.repeat(PARTICIPANT_RESULT_PAGE_BYTES)}})
  assert.deepEqual(shown, {id, revision: 5, instructions: selected.document.instructions, holder,
    members: [{id: holder, role: 'researcher', assignment_id: id, responsibility_id: 'investigation-A'}], next_after: after})
  const bound = await run({state: 'present', target: selected, records: members, next_after: null},
    [{ ...execution, participantId: holder }])
  assert.deepEqual(bound, {id, revision: 5, instructions: selected.document.instructions, holder,
    members: [{id: holder, role: 'researcher', assignment_id: id, responsibility_id: 'investigation-A',
      execution_id: execution.executionId, opening: null}], next_after: null})
  const vacant = await run({state: 'present', target: selected, records: [], next_after: null})
  assert.deepEqual(vacant, {id, revision: 5, instructions: selected.document.instructions, holder, members: [], next_after: null})
  const absent = {state: 'absent', target: null, records: [], next_after: null}
  assert.deepEqual(await run(absent), absent)
  const omitted = await run({state: 'present', target: {...selected, document: {current_holder_participant_id: holder}},
    records: [], next_after: null})
  assert.deepEqual(omitted, {id, revision: 5, missing_field: 'instructions', available_fields: ['current_holder_participant_id'],
    holder, members: [], next_after: null})
})

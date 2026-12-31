import assert from 'node:assert/strict'
import fs from 'node:fs/promises'
import os from 'node:os'
import path from 'node:path'
import test, { type TestContext } from 'node:test'
import { ParticipantCommunications } from './participant-communications.js'
import { ParticipantDecisionDelivery } from './participant-decision-delivery.js'
import type { JsonObject, OrganizationReadRequest } from './mission-bridge.js'

function ref(id: string, revision = 1) {
  return { kind: 'candidate', identity: id, revision, payload_sha256: revision.toString().padStart(64, '0') }
}
const assignment = (holder: string) => ({ kind: 'assignment', id: 'a.' + holder, revision: 2, holder_participant_id: holder,
  responsibility_id: 'r.' + holder, executive_participant_id: 'e.' + holder, lifecycle: 'active', work_disposition: 'continue' })
const use = { id: 'candidate:y@1', reference: ref('y'), contributor: 'y', origin_project_commit: 12, change_project_commit: 12,
  interpretations: ['declared_reliance'], objection: false, target_id: 'candidate:x@1', target_reference: ref('x'),
  target_contributor: 'x', affected_work: assignment('x'), source_work: assignment('y') }
const revision = { ...use, id: 'candidate:x@2', reference: ref('x', 2), contributor: 'x', source_work: assignment('x'),
  interpretations: ['previous_revision'], affected_work: assignment('y'),
  consumer: { id: 'candidate:y@1', reference: ref('y'), contributor: 'y', interpretations: ['declared_reliance'] } }

function key(id: string, commit: number, contributor: string | null) {
  return { id: 'candidate:' + id + '@1', reference: ref(id), change_project_commit: commit,
    origin_project_commit: commit, contributor }
}

async function setup(t: TestContext, office?: (participantId: string) => string | null) {
  const dir = await fs.mkdtemp(path.join(os.tmpdir(), 'rh-decision-'))
  t.after(() => fs.rm(dir, { force: true, recursive: true }))
  const presented: { id: string; text: string }[] = []
  const reads: OrganizationReadRequest[] = []
  const opts = { active: true, fail: false, formulation: false, moved: false, reading: false,
    page: { mission_id: 'm', project_commit_cut: 14, complete_through: 14, organization_commit_cut: 14,
      omissions: [], next_after: null, records: [use],
      source_activity: { security_refresh: false, sources: [key('y', 12, 'y')] } } as JsonObject }
  const build = () => {
    const mailbox = new ParticipantCommunications(path.join(dir, 'mail'), {
      authorize: async () => { throw Error('no worker action') },
      resolve: async target => ({ participantId: target.id, executionId: 'ex.' + target.id, nativeThreadId: 'n.' + target.id, acceptsInput: true }),
      present: async (target, input) => {
        presented.push({ id: target.participantId, text: input.text })
        return { state: 'accepted', nativeTurnId: 'turn' }
      },
      reconcile: async () => { throw Error('uncertain submission') },
    })
    return new ParticipantDecisionDelivery({
      runtime: dir, mission: 'm', workspace: 'science', enabled: () => opts.active, office,
      read: async (req, signal) => {
        reads.push(req)
        if (req.mode === 'decision_delivery') {
          if (opts.reading) return new Promise<JsonObject>((_, reject) =>
            signal.addEventListener('abort', () => reject(Error('read aborted')), { once: true }))
          return req.since === undefined ? { mission_id: 'm', project_commit_cut: 11 } : opts.page
        }
        assert.equal(req.mode, 'read')
        const id = req.id!
        const p = id.slice(2)
        const executive = id.startsWith('e.')
        const document = req.kind === 'responsibility'
          ? { lifecycle: 'active', current_holder_participant_id: 'e.' + p }
          : req.kind === 'assignment'
            ? { lifecycle: 'active', current_holder_participant_id: opts.moved ? 'different' : p, responsibility_id: 'r.' + p }
            : { status: 'active', role: executive ? 'executive' : 'researcher', execution_id: 'ex.' + id, native_thread_id: 'n.' + id,
              assignment_id: executive ? null : 'a.' + id, responsibility_id: 'r.' + (executive ? p : id) }
        return { records: [{ record_id: id, document }] }
      },
      opening: () => opts.formulation ? 'formulate_first' : 'inherited',
      report: async input => {
        const message = await mailbox.reportOwnerEvent(input)
        if (opts.fail) throw new Error('lost receipt after acceptance')
        return message
      },
    })
  }
  const service = build()
  await service.advance()
  assert.deepEqual(reads, [{ mode: 'decision_delivery' }])
  assert.equal(service.status().through, 11)
  return { build, service, opts, reads, presented }
}

test('start at installation cut, deliver exact uses without a central relay, recover lost receipt once and keep ordinary citations quiet', async t => {
  const f = await setup(t)
  f.opts.page.records = [use, use, { ...use, interpretations: ['citation'], affected_work: assignment('unrelated') }]
  f.opts.fail = true
  await f.service.advance()
  assert.equal(f.service.status().failure, 'dispatch')
  assert.equal(f.service.status().through, 11)
  assert.deepEqual(f.service.overview().recent, [])
  assert.deepEqual(f.presented.map(x => x.id), ['x'])
  f.opts.fail = false
  const restored = f.build()
  await restored.advance()
  assert.equal(restored.status().failure, null)
  assert.equal(restored.status().through, 14)
  assert.deepEqual(restored.overview().sources_by_kind, { candidate: 1 })
  assert.deepEqual(f.presented.map(x => x.id), ['x', 'e.y'])
  assert.match(f.presented[0].text, /candidate:y@1/)
  assert.match(f.presented[0].text, /candidate:x@1/)
  assert.match(f.presented[0].text, /rh_mission_calculation/)
  const addressed = JSON.parse(f.presented[0].text)
  assert.equal(addressed.kind, 'participant_communication')
  assert.ok(addressed.body.includes(JSON.stringify({ action: 'list', execution_id: 'ex.x', native_thread_id: 'n.x' })))
})

test('science overview sees unlinked sources once across a sparse cut without dispatch or an extra read', async t => {
  const f = await setup(t)
  f.opts.formulation = true
  assert.equal(f.service.overview().read_recent, null)
  const changed = { ...key('other', 12, 'person.a'), private_note: 'Never include this' }
  f.opts.page = { ...f.opts.page, records: [], complete_through: 12, organization_commit_cut: 16,
    next_after: ['hash', 'more'], source_activity: { security_refresh: false, sources: [changed] } }
  await f.service.advance()
  const first = f.service.overview()
  assert.equal(first.through, 12)
  assert.equal(first.cut, 14)
  assert.equal(first.observed, 16)
  assert.equal(first.lag, 4)
  assert.equal(first.preview_since, 11)
  assert.equal(Object.hasOwn(first, 'teams'), false)
  assert.equal(first.preview_gaps, 0)
  assert.doesNotMatch(JSON.stringify(first), /Never include this|payload_sha256|hash/)
  f.opts.page = { ...f.opts.page, next_after: null, complete_through: 14,
    source_activity: { security_refresh: false, sources: [key('another', 13, 'person.b'), key('later', 14, 'person.a')] } }
  await f.service.advance()
  const latest = f.service.overview()
  assert.deepEqual(latest.sources_by_kind, { candidate: 3 })
  assert.equal(latest.outside_sample, 1)
  assert.equal(latest.lag, 2)
  const recent = latest.recent as JsonObject[]
  assert.deepEqual(recent.map(x => x.id), ['candidate:later@1', 'candidate:another@1'])
  assert.deepEqual(latest.catch_up, { tool: 'rh_mission_organization', operation: 'list',
    input: { kind: 'research_decisions', focus: { view: 'changes', since: 0 } } })
  assert.deepEqual(latest.recent_changes, latest.catch_up)
  const read = latest.read_recent as { tool: string; mode: string; selection: JsonObject }
  assert.equal(read.tool, 'rh_mission_research_read')
  assert.equal(read.mode, 'retrieve')
  assert.equal(read.selection.mode, 'read')
  assert.deepEqual(read.selection.ids, recent.map(x => x.id))
  recent[0].id = 'mutated'
  assert.doesNotMatch(JSON.stringify(f.service.overview()), /mutated/)
  assert.deepEqual(f.reads.map(r => r.mode), ['decision_delivery', 'decision_delivery', 'decision_delivery'])
  assert.deepEqual(f.presented, [])
  // A cold process retains the durable delivery position, never a claim
  // that a person read a preview. Explicit history still begins at zero.
  const cold = f.build()
  f.opts.page = { ...f.opts.page, complete_through: 16, project_commit_cut: 16,
    source_activity: { security_refresh: false, sources: [] } }
  await cold.advance()
  assert.equal(f.reads.at(-1)?.since, 14)
  assert.equal(cold.overview().through, 16)
  assert.deepEqual(cold.overview().recent, [])
  assert.deepEqual(cold.overview().catch_up, latest.catch_up)
})

test('recent changes use the observed cut independently of the delivery checkpoint or any claimed reading', async t => {
  const f = await setup(t)
  const cold = f.build()
  assert.equal(cold.overview().recent_changes, null)
  const row = { ...key('prior', 13, 'person.a'), id: 'evidence:prior@1',
    reference: { ...ref('prior'), kind: 'evidence' }, origin_project_commit: 7 }
  f.opts.page = { ...f.opts.page, records: [], organization_commit_cut: 191,
    source_activity: { security_refresh: false, sources: [row] } }
  await cold.advance()
  const overview = cold.overview()
  assert.equal(overview.through, 14)
  assert.equal(overview.observed, 191)
  assert.deepEqual(overview.recent, [{ id: 'evidence:prior@1', origin_project_commit: 7,
    change_project_commit: 13, contributor: 'person.a' }])
  assert.deepEqual(overview.recent_changes, { tool: 'rh_mission_organization', operation: 'list',
    input: { kind: 'research_decisions', focus: { view: 'changes', since: 127 } } })
  assert.deepEqual(overview.catch_up, { tool: 'rh_mission_organization', operation: 'list',
    input: { kind: 'research_decisions', focus: { view: 'changes', since: 0 } } })
  assert.equal(overview.outside_sample, 0)
  assert.deepEqual(f.presented, [])
  assert.deepEqual(f.reads, [{ mode: 'decision_delivery' }, { mode: 'decision_delivery', since: 11 }])
})

test('a malformed preview cannot block notices, consume extra reads or expose the source', async t => {
  const f = await setup(t)
  f.opts.page.source_activity = { security_refresh: false, sources: [{ ...key('hidden', 12, 'x'), reference: ref('wrong') }] }
  f.opts.page.omissions = ['omitted private reason']
  await f.service.advance()
  assert.deepEqual(f.presented.map(x => x.id), ['x', 'e.y'])
  assert.equal(f.service.status().failure, null)
  const view = f.service.overview()
  assert.equal(view.through, 14)
  assert.equal(view.preview_gaps, 1)
  assert.equal(view.omissions, 1)
  assert.deepEqual(view.recent, [])
  assert.doesNotMatch(JSON.stringify(view), /hidden|wrong|private reason/)
})

test('preview bounds displayed keys, keeps all observed counts and drops earlier keys after a disposition', async t => {
  const f = await setup(t)
  f.opts.page = { ...f.opts.page, records: [], project_commit_cut: 23, complete_through: 23, organization_commit_cut: 23,
    source_activity: { security_refresh: false,
      sources: Array.from({ length: 12 }, (_, i) => key('trial.' + i, 12 + i, i === 11 ? null : 'participant.' + i)) } }
  await f.service.advance()
  const view = f.service.overview()
  assert.deepEqual(view.sources_by_kind, { candidate: 12 })
  assert.equal((view.recent as JsonObject[]).length, 8)
  assert.equal(view.outside_sample, 4)
  assert.equal((view.recent as JsonObject[])[0].contributor, null)
  f.opts.page = { ...f.opts.page, project_commit_cut: 24, complete_through: 24, organization_commit_cut: 24,
    source_activity: { security_refresh: true, sources: [key('final', 24, 'other')] } }
  await f.service.advance()
  assert.deepEqual(f.service.overview().sources_by_kind, { candidate: 13 })
  assert.doesNotMatch(JSON.stringify(f.service.overview()), /trial\./)
  assert.deepEqual(f.presented, [])
})

type PreviewBucket = { sources: number; newest: JsonObject | null }
function teams(service: ParticipantDecisionDelivery) {
  return service.overview().teams as {
    since: number | null
    observed_sources: number
    offices: Array<PreviewBucket & { responsibility_id: string; submitters: number }>
    changed: PreviewBucket
    missing: PreviewBucket
    unattributed: PreviewBucket
    evicted: PreviewBucket
  }
}

test('Role1 sees one latest exact revision per effective office even when one team fills the entire recent sample', async t => {
  const f = await setup(t, id => id.startsWith('quiet') ? 'work.quiet' : 'work.large')
  const prior = { ...key('prior', 12, 'quiet.a'), id: 'evidence:prior@1', reference: { ...ref('prior'), kind: 'evidence' },
    origin_project_commit: 5, raw: 'private text' }
  const sources = [prior, key('first', 12, 'busy.a'), key('later', 13, 'busy.a'),
    ...Array.from({ length: 9 }, (_, i) => key('work' + i, 14, 'other.' + i))]
  f.opts.page = { ...f.opts.page, records: [], source_activity: { security_refresh: false, sources } }
  await f.service.advance()
  assert.doesNotMatch(JSON.stringify(f.service.overview().recent), /quiet/)
  const preview = teams(f.service)
  assert.equal(preview.since, 11)
  assert.equal(preview.observed_sources, 12)
  assert.deepEqual(preview.offices, [
    { responsibility_id: 'work.quiet', submitters: 1, sources: 1, newest: { id: 'evidence:prior@1',
      origin_project_commit: 5, change_project_commit: 12, contributor: 'quiet.a' } },
    { responsibility_id: 'work.large', submitters: 10, sources: 11, newest: { id: 'candidate:work8@1',
      origin_project_commit: 14, change_project_commit: 14, contributor: 'other.8' } },
  ])
  assert.doesNotMatch(JSON.stringify(preview), /payload_sha256|private text|reference/)
  preview.offices[0].newest!.id = 'mutated'
  assert.equal(teams(f.service).offices[0].newest!.id, 'evidence:prior@1')
  assert.deepEqual(f.presented, [])
  assert.deepEqual(f.reads, [{ mode: 'decision_delivery' }, { mode: 'decision_delivery', since: 11 }])
})

test('office changes and unresolved submitters remain separate from current team counts across observations', async t => {
  const owners = new Map([['a', 'old'], ['b', 'other'], ['c', 'invalid name']])
  const f = await setup(t, id => {
    if (id === 'd' && !owners.has(id)) throw Error('private office lookup detail')
    return owners.get(id) ?? null
  })
  f.opts.page = { ...f.opts.page, records: [], source_activity: { security_refresh: false, sources: [
    key('a0', 12, 'a'), key('a1', 13, 'a'), key('b', 13, 'b'), key('c', 13, 'c'), key('d', 14, 'd'), key('anon', 14, null),
  ] } }
  await f.service.advance()
  const before = teams(f.service)
  assert.equal(before.observed_sources, 6)
  assert.equal(before.offices.length, 2)
  assert.equal(before.missing.sources, 2)
  assert.equal(before.unattributed.sources, 1)
  assert.doesNotMatch(JSON.stringify(before), /private office|invalid name/)
  owners.set('a', 'next')
  owners.delete('b')
  owners.set('c', 'next')
  owners.set('d', 'next')
  const shifted = teams(f.service)
  assert.deepEqual(shifted.offices, [])
  assert.equal(shifted.changed.sources, 2)
  assert.equal(shifted.changed.newest!.id, 'candidate:a1@1')
  assert.equal(shifted.missing.sources, 3)
  assert.equal(shifted.unattributed.newest!.id, 'candidate:anon@1')
  assert.deepEqual(teams(f.service), shifted)
  f.opts.page = { ...f.opts.page, project_commit_cut: 15, organization_commit_cut: 15, complete_through: 15,
    source_activity: { security_refresh: false, sources: [key('a2', 15, 'a'), key('d2', 15, 'd')] } }
  await f.service.advance()
  const latest = teams(f.service)
  assert.equal(latest.observed_sources, 8)
  assert.deepEqual(latest.offices.map(r => [r.responsibility_id, r.sources, r.submitters]), [['next', 2, 2]])
  assert.deepEqual(latest.changed, shifted.changed)
  assert.deepEqual(latest.missing, shifted.missing)
  assert.deepEqual(latest.unattributed, shifted.unattributed)
  latest.unattributed.newest!.id = 'mutated'
  assert.equal(teams(f.service).unattributed.newest!.id, 'candidate:anon@1')
  assert.equal(f.service.status().failure, null)
  assert.deepEqual(f.presented, [])
})

test('team pointers follow successful checkpoints only and a cold Host makes no claim about earlier observations', async t => {
  const f = await setup(t, () => 'office')
  f.opts.fail = true
  await f.service.advance()
  assert.equal(f.service.status().failure, 'dispatch')
  assert.equal(teams(f.service).observed_sources, 0)
  assert.equal(teams(f.service).since, null)
  f.opts.fail = false
  const restored = f.build()
  await restored.advance()
  assert.equal(teams(restored).observed_sources, 1)
  assert.equal(teams(restored).offices[0].newest!.id, 'candidate:y@1')
  const cold = f.build()
  f.opts.page = { ...f.opts.page, records: [], project_commit_cut: 15, organization_commit_cut: 15, complete_through: 15,
    source_activity: { security_refresh: false, sources: [] } }
  await cold.advance()
  assert.equal(teams(cold).since, 14)
  assert.deepEqual(teams(cold).offices, [])
  assert.equal(teams(cold).observed_sources, 0)
  assert.deepEqual(f.presented.map(x => x.id), ['x', 'e.y'])
})

test('security dispositions and malformed pages drop earlier team keys including exception buckets', async t => {
  const f = await setup(t, id => id === 'missing' ? null : 'office')
  f.opts.page = { ...f.opts.page, records: [], source_activity: { security_refresh: false,
    sources: [key('earlier1', 12, 'p'), key('earlier2', 13, null), key('earlier3', 14, 'missing')] } }
  await f.service.advance()
  assert.equal(teams(f.service).observed_sources, 3)
  f.opts.page = { ...f.opts.page, project_commit_cut: 17, complete_through: 14, next_after: ['cursor', 'position'],
    organization_commit_cut: 17, source_activity: { security_refresh: true, sources: [key('replacement', 15, 'p')] } }
  await f.service.advance()
  const fresh = teams(f.service)
  assert.doesNotMatch(JSON.stringify(fresh), /earlier/)
  assert.equal(fresh.observed_sources, 1)
  assert.equal(fresh.offices[0].newest!.id, 'candidate:replacement@1')
  assert.equal(fresh.since, 14)
  assert.deepEqual(f.service.overview().sources_by_kind, { candidate: 4 })
  f.opts.page = { ...f.opts.page, complete_through: 17, next_after: null, omissions: ['restricted'],
    source_activity: { security_refresh: false,
      sources: [key('partial', 16, 'a'), { ...key('broken', 17, 'p'), reference: ref('invalid') }] } }
  await f.service.advance()
  assert.equal(f.service.status().failure, null)
  assert.equal(f.service.status().through, 17)
  assert.equal(f.service.overview().preview_gaps, 1)
  assert.equal(f.service.overview().omissions, 1)
  assert.equal(teams(f.service).since, null)
  assert.equal(teams(f.service).observed_sources, 0)
  assert.doesNotMatch(JSON.stringify(teams(f.service)), /replacement|partial@|broken|restricted/)
  assert.deepEqual(f.presented, [])
})

test('a long-lived Host bounds submitter retention independently of messages, polling or active teams', async t => {
  const f = await setup(t, () => 'office')
  for (let page = 0; page < 43; page++) {
    const cut = 12 + page
    const sources = Array.from({ length: 12 }, (_, i) => {
      const id = String(12 * page + i).padStart(3, '0')
      return key('s' + id, cut, 'p.' + id)
    })
    f.opts.page = { ...f.opts.page, records: [], project_commit_cut: cut, complete_through: cut, organization_commit_cut: cut,
      source_activity: { security_refresh: false, sources } }
    await f.service.advance()
  }
  const view = teams(f.service)
  assert.equal(view.observed_sources, 516)
  assert.equal(view.offices.length, 1)
  assert.equal(view.offices[0].submitters, 512)
  assert.equal(view.offices[0].sources, 512)
  assert.equal(view.offices[0].newest!.id, 'candidate:s515@1')
  assert.equal(view.evicted.sources, 4)
  assert.equal(view.evicted.newest!.id, 'candidate:s003@1')
  assert.equal(f.reads.length, 44)
  assert.deepEqual(f.presented, [])
})

test('downstream changes cross sparse pages under their original cut, while mere recognition receives no implied reliance', async t => {
  const f = await setup(t)
  const next = ['cursor', 'position']
  f.opts.page = { ...f.opts.page, complete_through: 11, next_after: next, records: [] }
  await f.service.advance()
  const restored = f.build()
  f.opts.page = { ...f.opts.page, complete_through: 14, organization_commit_cut: 16, next_after: null, records: [
    revision, { ...revision, affected_work: assignment('z'), consumer: { ...revision.consumer, interpretations: ['recognition_or_history'] } },
  ] }
  await restored.advance()
  assert.deepEqual(f.reads[2], { mode: 'decision_delivery', since: 11, after: next })
  assert.equal(restored.status().through, 14)
  assert.equal(restored.status().observed, 16)
  assert.deepEqual(f.presented.map(x => x.id), ['y'])
  assert.match(f.presented[0].text, /candidate:x@2/)
})

test('supervision change fails closed until the current page is resolved, no inherited injection for independent openings', async t => {
  const f = await setup(t)
  f.opts.moved = true
  await f.service.advance()
  assert.equal(f.service.status().failure, 'dispatch')
  assert.equal(f.service.status().through, 11)
  assert.equal(f.presented.length, 0)
  f.opts.moved = false
  f.opts.formulation = true
  f.opts.page.records = [{ ...revision, objection: true }, { ...revision, affected_work: assignment('new') }]
  await f.service.advance()
  assert.equal(f.service.status().through, 14)
  assert.deepEqual(f.presented.map(x => x.id), ['y'])
  assert.equal(f.service.status().ineligible, 2)
})

test('a hold interrupts a pending reader without consuming an event or dispatching input', async t => {
  const f = await setup(t)
  f.opts.reading = true
  const pending = f.service.advance()
  f.opts.active = false
  f.service.update()
  await pending
  assert.equal(f.service.status().through, 11)
  assert.equal(f.service.status().failure, null)
  assert.equal(f.presented.length, 0)
  f.opts.reading = false
  f.opts.active = true
  await f.service.advance()
  await f.service.close()
  assert.equal(f.service.status().through, 14)
  assert.equal(f.presented.length, 2)
})

test('an objection reaches the actual author and current owner, never formal or closed work, unrelated cases or a false admission', async t => {
  const f = await setup(t)
  f.opts.page.records = [{ ...use, objection: true, interpretations: ['objection_record'] },
    { ...use, objection: true, affected_work: { ...assignment('z'), work_disposition: 'stop' }, interpretations: ['objection_record'] }]
  await f.service.advance()
  assert.deepEqual(f.presented.map(x => x.id), ['x', 'e.x'])
  assert.match(f.presented[0].text, /Links alone do not establish dependence, error, or approval/)
  assert.equal(f.service.status().through, 14)
})

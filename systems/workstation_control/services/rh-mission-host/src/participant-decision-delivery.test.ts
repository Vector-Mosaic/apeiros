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

async function setup(t: TestContext) {
  const dir = await fs.mkdtemp(path.join(os.tmpdir(), 'rh-decision-'))
  t.after(() => fs.rm(dir, { force: true, recursive: true }))
  const presented: { id: string; text: string }[] = []
  const reads: OrganizationReadRequest[] = []
  const opts = { active: true, fail: false, formulation: false, moved: false, reading: false,
    page: { mission_id: 'm', project_commit_cut: 14, complete_through: 14, organization_commit_cut: 14,
      omissions: [], next_after: null, records: [use] } as JsonObject }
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
      runtime: dir, mission: 'm', workspace: 'science', enabled: () => opts.active,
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
  assert.deepEqual(f.presented.map(x => x.id), ['x'])
  f.opts.fail = false
  const restored = f.build()
  await restored.advance()
  assert.equal(restored.status().failure, null)
  assert.equal(restored.status().through, 14)
  assert.deepEqual(f.presented.map(x => x.id), ['x', 'e.y'])
  assert.match(f.presented[0].text, /candidate:y@1/)
  assert.match(f.presented[0].text, /candidate:x@1/)
  assert.match(f.presented[0].text, /rh_mission_calculation/)
  const addressed = JSON.parse(f.presented[0].text)
  assert.equal(addressed.kind, 'participant_communication')
  assert.ok(addressed.body.includes(JSON.stringify({ action: 'list', execution_id: 'ex.x', native_thread_id: 'n.x' })))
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
